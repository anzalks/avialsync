"""Release-readiness 100% line and branch coverage tests for Phase A and shared core modules."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from avialsync.core import registry as registry_module
from avialsync.core.analyzer_api import (
    AnalyzerContext,
    AnalyzerResult,
    OverlayLayerSpec,
    VideoAnalyzerPlugin,
    default_display_name,
)
from avialsync.core.classical_csv_writer import (
    write_dlc_2d_csv,
    write_event_timeseries_csv,
    write_tracked_3d_csv,
)
from avialsync.core.commands import (
    ClearCameraOverlayOverridesCommand,
    ClearIdentitySwapsCommand,
    MoveMarkerCommand,
    RelabelMarkerCommand,
    RemoveSourceCommand,
    ResetSessionCommand,
    SetChannelGroupVisibleCommand,
    SetCustomMarkerCommand,
    SetIdentitySwapCommand,
    SetImagingLayoutCommand,
    SetImagingViewCommand,
    SetLadderStepCommand,
    SetPhysicalPropCommand,
    SetROICalibrationCommand,
    SetSourceMappingCommand,
    SetTrackedPointCommand,
    SetVideoLevelsCommand,
    SetWheelCommand,
)
from avialsync.core.custom_markers import CustomMarker
from avialsync.core.document import Document, SourceRecord
from avialsync.core.identity_swaps import SwapEvent
from avialsync.core.physical_props import Ladder, LadderPoint, LadderStep, StepClick
from avialsync.core.plane_view import PlaneView
from avialsync.core.plugin_check import check_path, list_plugins
from avialsync.core.prop_context import PropContext
from avialsync.core.registry import LoaderRegistry
from avialsync.core.roi_calibration import CalibrationAnchor, fit_scale_2pt
from avialsync.core.rois import (
    CircleROI,
    PolygonROI,
    RectROI,
    ROIStore,
    WellGridROI,
    _well_row_label,
    rasterize_roi,
    read_roi_calibration,
    read_rois,
    roi_from_dict,
    roi_sidecar_path,
    roi_to_dict,
    write_rois,
)
from avialsync.core.session import SessionState, SyncProvenance, _encode_sync_provenance
from avialsync.core.session_io import (
    _reusable_sidecar_digest,
    exact_mapping_dir,
    load_exact_sidecars,
    parse_camera_rois,
    parse_roi_calibrations,
    prune_exact_sidecars,
)
from avialsync.core.source import (
    ChannelInfo,
    SessionItem,
    SessionLayout,
    SessionSource,
    TimeSeriesSource,
    TriggerSource,
    VideoSource,
    container_of,
    display_unit,
    source_display_name,
    source_exists,
    source_size_bytes,
)
from avialsync.core.wheel import Wheel, WheelFit, WheelGeometry, WheelSpec
from tests.test_document import FakeTarget

# ── 1. core/rois.py 100% branch coverage ─────────────────────────────


def test_rois_validation_edge_cases_and_sidecar_branches(tmp_path: Path) -> None:
    assert _well_row_label(0) == "A"
    assert _well_row_label(25) == "Z"
    assert _well_row_label(26) == "AA"

    with pytest.raises(ValueError, match="ROI role"):
        RectROI("r", "Bad", 0.0, 0.0, 10.0, 10.0, role="invalid")
    with pytest.raises(ValueError, match="finite"):
        RectROI("r", "NaN", float("nan"), 0.0, 10.0, 10.0)
    with pytest.raises(ValueError, match="non-negative"):
        CircleROI("c", "Neg", 0.0, 0.0, -1.0)
    with pytest.raises(ValueError, match="rows and cols"):
        WellGridROI("g", "G", 0, 2, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)))
    with pytest.raises(ValueError, match="4 corner"):
        WellGridROI("g", "G", 2, 2, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0)))
    with pytest.raises(ValueError, match="well_radius_fraction"):
        WellGridROI("g", "G", 2, 2, ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)), 1.5)

    # Z-order corners fallback + empty roi_id branch.
    z_grid = WellGridROI(
        "", "ZGrid", 2, 2, ((0.0, 0.0), (40.0, 0.0), (0.0, 40.0), (40.0, 40.0)), 0.4
    )
    z_wells = z_grid.well_circles()
    assert [w.roi_id for w in z_wells] == ["A1", "A2", "B1", "B2"]

    with patch.object(PlaneView, "pixel", return_value=None):
        assert z_grid.well_circles() == ()

    # Rasterization edge branches: empty shape, zero-size, off-canvas, degenerate polygon, bad type.
    rect = RectROI("r", "R", 2.0, 2.0, 4.0, 4.0)
    assert rasterize_roi(rect, (0, 10)).shape == (0, 10)
    assert not np.any(rasterize_roi(RectROI("z", "Z", 2.0, 2.0, 0.0, 4.0), (10, 10)))
    assert not np.any(rasterize_roi(RectROI("off", "Off", -10.0, -10.0, 3.0, 3.0), (10, 10)))
    assert not np.any(rasterize_roi(CircleROI("cz", "CZ", 5.0, 5.0, 0.0), (10, 10)))
    assert not np.any(rasterize_roi(CircleROI("co", "CO", -20.0, -20.0, 2.0), (10, 10)))
    assert not np.any(rasterize_roi(PolygonROI("p2", "P2", ((1.0, 1.0), (4.0, 4.0))), (10, 10)))
    assert not np.any(
        rasterize_roi(
            PolygonROI("po", "PO", ((-10.0, -10.0), (-5.0, -10.0), (-7.0, -5.0))), (10, 10)
        )
    )
    # Polygon with one edge completely above y=0 so `np.any(active)` is False on that edge.
    clipped_poly = PolygonROI("cp", "CP", ((2.0, -10.0), (8.0, -5.0), (8.0, 6.0), (2.0, 6.0)))
    assert np.any(rasterize_roi(clipped_poly, (10, 10)))

    with pytest.raises(TypeError, match="Unsupported ROI"):
        rasterize_roi("not_an_roi", (10, 10))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Unsupported ROI"):
        roi_to_dict("not_an_roi")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="sequence"):
        roi_from_dict({"kind": "polygon", "roi_id": "p", "vertices": "bad"})
    with pytest.raises(ValueError, match="length 2"):
        roi_from_dict({"kind": "polygon", "roi_id": "p", "vertices": [[1.0]]})
    with pytest.raises(ValueError, match="Unknown ROI kind"):
        roi_from_dict({"kind": "mystery", "roi_id": "m"})

    # ROIStore branches.
    store = ROIStore()
    store.set_camera("cam0", (rect,))
    cal = fit_scale_2pt(
        "cam0",
        (
            CalibrationAnchor("a0", "A0", (0.0, 0.0), (0.0, 0.0, 0.0)),
            CalibrationAnchor("a1", "A1", (100.0, 0.0), (50.0, 0.0, 0.0)),
        ),
    )
    store.set_calibration("cam0", cal)
    assert "cam0" in store.all_calibrations()
    cal_dict = store.calibrations_to_dict()
    store.load_calibrations(cal_dict)
    assert store.calibration_for("cam0") == cal
    store.set_camera("cam0", ())
    assert store.for_camera("cam0") == ()
    store.set_calibration("cam0", None)
    assert store.calibration_for("cam0") is None
    store.set_camera("cam1", (rect,))
    store.forget_camera("cam1")
    assert store.all_cameras() == {}
    store.set_camera("cam2", (rect,))
    store.clear()
    assert store.all_cameras() == {}
    store.load({"": [roi_to_dict(rect)], "empty": [], "bad": "skip"})  # type: ignore[dict-item]
    assert store.all_cameras() == {}
    store.load_calibrations({"": {}, "bad": "skip"})  # type: ignore[dict-item]
    assert store.all_calibrations() == {}

    # Sidecar direct-path & error branches.
    missing_vid = tmp_path / "missing.mp4"
    assert read_rois(missing_vid) == ()
    assert read_roi_calibration(missing_vid) is None

    direct_sidecar = roi_sidecar_path(tmp_path / "direct.mp4")
    write_rois(direct_sidecar, (rect,), calibration=cal)
    assert read_rois(direct_sidecar) == (rect,)
    assert read_roi_calibration(direct_sidecar) is not None

    bad_fmt = roi_sidecar_path(tmp_path / "badfmt.mp4")
    bad_fmt.write_text('format = "wrong/9"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported ROI sidecar format"):
        read_rois(bad_fmt)

    bad_list = roi_sidecar_path(tmp_path / "badlist.mp4")
    bad_list.write_text('format = "avialsync-roi/1"\nroi = "not_a_list"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed"):
        read_rois(bad_list)


# ── 2. core/analyzer_api.py & core/plugin_check.py ───────────────────


def test_analyzer_api_defaults_and_plugin_check_branches(tmp_path: Path) -> None:
    class Plugin(VideoAnalyzerPlugin):
        def analyze(
            self,
            context: AnalyzerContext,
            progress: Callable[[int, str], None],
            is_cancelled: Callable[[], bool],
        ) -> AnalyzerResult:
            return AnalyzerResult()

    assert default_display_name(Plugin) == "Plugin"
    assert Plugin.display_aliases() == []
    assert Plugin.plugin_id() == "plugin"
    assert Plugin.settings() == ()
    Plugin.configure({"k": 1})
    assert Plugin.overlay_layers() == ()

    class RaisingOverlayAnalyzer(VideoAnalyzerPlugin):
        @classmethod
        def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]:
            raise RuntimeError("broken overlay spec")

        def analyze(self, context: Any, progress: Any, is_cancelled: Any) -> AnalyzerResult:
            return AnalyzerResult()

    class EmptyOverlayAnalyzer(VideoAnalyzerPlugin):
        @classmethod
        def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]:
            return (
                OverlayLayerSpec("valid.id", "Valid"),
                OverlayLayerSpec("", ""),
            )

        def analyze(self, context: Any, progress: Any, is_cancelled: Any) -> AnalyzerResult:
            return AnalyzerResult()

    fake_reg = SimpleNamespace(
        plugins=lambda: [
            ("analyzer", Plugin, "built in"),
            ("analyzer", RaisingOverlayAnalyzer, "drop-in a"),
            ("analyzer", EmptyOverlayAnalyzer, "drop-in b"),
        ],
        is_enabled=lambda _cls: True,
        plugin_errors=[],
    )
    rep = list_plugins(fake_reg)  # type: ignore[arg-type]
    assert not rep.ok
    assert any("overlay_layers raised RuntimeError" in p for p in rep.problems)
    assert any("OverlayLayerSpec with id and label" in p for p in rep.problems)

    # _check_item valid absolute epoch + _check_source non-standard loader class branch.
    class UnknownKindLoader:
        @classmethod
        def display_name(cls) -> str:
            return "Unknown Kind"

    class ValidEpochScanner:
        @classmethod
        def display_name(cls) -> str:
            return "Valid Scanner"

        def scan(self, path: Path, _reg: object) -> SessionLayout:
            return SessionLayout(
                items=[SessionItem(path / "item.bin", UnknownKindLoader, source_epoch=1.7e9)]  # type: ignore[arg-type]
            )

    scan_reg = SimpleNamespace(
        find_best_session=lambda _p: ValidEpochScanner,
        tied_sessions=lambda _p: [],
        find_best_loader=lambda _p: None,
        tied_loaders=lambda _p: [],
    )
    path_rep = check_path(scan_reg, tmp_path)  # type: ignore[arg-type]
    assert path_rep.ok


# ── 3. core/classical_csv_writer.py 100% branch coverage ─────────────


def test_classical_csv_writer_all_validation_and_optional_branches(tmp_path: Path) -> None:
    src_file = tmp_path / "source_cam.mp4"
    src_file.write_bytes(b"video")

    with pytest.raises(ValueError, match="frame_count"):
        write_dlc_2d_csv(tmp_path / "neg.csv", "sc", -1, {})
    with pytest.raises(ValueError, match="shape"):
        write_dlc_2d_csv(tmp_path / "badshape.csv", "sc", 2, {"p": np.zeros((2, 4))})

    # 2-column (N, 2) track + non-finite likelihood fallback to 1.0 + multi-animal inference.
    xy_only = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float64)
    nan_lik = np.array([[5.0, 6.0, np.nan], [7.0, 8.0, 0.5]], dtype=np.float64)
    out_ma = write_dlc_2d_csv(
        tmp_path / "ma_inferred.csv",
        "sc",
        2,
        tracks={
            ("m1", "nose"): xy_only,
            "m1:ear": nan_lik,
            "m2_tail": xy_only,
            "unrelated": xy_only,
            99: xy_only,
        },
        individuals=("m1", "m2"),
        bodyparts=(),
        sources=(src_file,),
    )
    assert out_ma.is_file()

    # Empty multi-animal tracks + unmatched multi-animal KeyError.
    empty_ma = write_dlc_2d_csv(
        tmp_path / "ma_empty.csv", "sc", 1, tracks={}, individuals=("m1",), bodyparts=()
    )
    assert empty_ma.is_file()
    with pytest.raises(KeyError, match="matched"):
        write_dlc_2d_csv(
            tmp_path / "ma_nomatch.csv",
            "sc",
            1,
            tracks={"other:nose": np.ones((1, 3))},
            individuals=("m1",),
            bodyparts=("nose",),
        )

    # 3D CSV validation & optional-omitted branches.
    with pytest.raises(ValueError, match="equal length"):
        write_tracked_3d_csv(tmp_path / "3d_len.csv", [0, 1], [0.0], {})
    with pytest.raises(ValueError, match="shape"):
        write_tracked_3d_csv(tmp_path / "3d_shape.csv", [0], [0.0], {"p": np.zeros((1, 2))})
    with pytest.raises(ValueError, match="derived"):
        write_tracked_3d_csv(
            tmp_path / "3d_der.csv",
            [0, 1],
            [0.0, 0.1],
            {"p": np.zeros((2, 3))},
            derived={"spd": [1.0]},
        )
    plain_3d = write_tracked_3d_csv(
        tmp_path / "3d_plain.csv",
        [0, 1],
        [0.0, float("nan")],
        {"p": np.ones((2, 3))},
        sources=(src_file,),
    )
    assert plain_3d.is_file()

    # Event timeseries CSV validation & optional-omitted branches.
    with pytest.raises(ValueError, match="finite"):
        write_event_timeseries_csv(tmp_path / "ev_nan.csv", [0.0, float("nan")], {})
    with pytest.raises(ValueError, match="monotonically"):
        write_event_timeseries_csv(tmp_path / "ev_mono.csv", [1.0, 0.5], {})
    with pytest.raises(ValueError, match="match len"):
        write_event_timeseries_csv(tmp_path / "ev_len.csv", [0.0, 0.1], {"ch": [1.0]})

    plain_ev = write_event_timeseries_csv(
        tmp_path / "ev_plain.csv",
        [0.0, 0.1],
        {"ch": [1.0, float("nan")]},
        sources=(src_file,),
    )
    assert plain_ev.is_file()
    empty_ev = write_event_timeseries_csv(tmp_path / "ev_empty.csv", [], {})
    assert empty_ev.is_file()


# ── 4. core/registry.py & _BUILTIN_ANALYZERS 100% branch coverage ────


def test_registry_warmup_double_lock_builtin_analyzers_and_accessors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        registry_module,
        "_BUILTIN_ANALYZERS",
        (("avialsync.analyzers.nonexistent_builtin_test", "BrokenBuiltinAnalyzer"),),
    )
    reg = LoaderRegistry(plugin_dirs=[])
    reg.start_warmup()
    # Second call while warm-up is running/done hits early return.
    reg.start_warmup()
    assert reg._warmup is not None
    reg._warmup.join(timeout=10.0)
    assert any(name == "BrokenBuiltinAnalyzer" for name, _reason in reg.plugin_errors)

    assert reg.find_best_loader(tmp_path / "cam0_mp4_avialroi.toml") is None
    assert isinstance(reg.sessions(), list)
    assert isinstance(reg.analyzers(), list)
    assert len(reg.triggers()) >= 1
    trig_csv = tmp_path / "triggers.csv"
    trig_csv.write_text("time,line\n0.0,1\n", encoding="utf-8")
    _ = reg.trigger_for(trig_csv)

    # Exercise inner double-checked lock in ensure_discovered().
    locked_reg = LoaderRegistry(plugin_dirs=[])
    entered = threading.Event()

    def _waiter() -> None:
        entered.set()
        locked_reg.ensure_discovered()

    with locked_reg._lock:
        worker = threading.Thread(target=_waiter)
        worker.start()
        entered.wait(timeout=2.0)
        locked_reg._discovered = True
    worker.join(timeout=2.0)


# ── 5. core/session.py & core/session_io.py 100% branch coverage ─────


def test_session_and_session_io_exact_sidecar_and_validation_branches(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="Expected SyncProvenance"):
        _encode_sync_provenance("bad")  # type: ignore[arg-type]

    assert parse_camera_rois("bad") == {}
    assert parse_roi_calibrations("bad") == {}

    no_suffix = tmp_path / "session_plain"
    assert exact_mapping_dir(no_suffix) == tmp_path / "session_plain_avv_sync"

    # Large (> 500 pairs) exact-sync save twice exercises both creation and digest reuse,
    # plus prune_exact_sidecars branches.
    master = np.linspace(0.0, 10.0, 505, dtype=np.float64)
    source = master + 0.25
    prov = SyncProvenance(
        reference_id="ref",
        target_id="vid",
        offset=0.25,
        drift_ms_per_hour=0.0,
        rms_residual=0.0,
        max_residual=0.0,
        matched_count=505,
        rejected_count=0,
        tolerance=0.01,
        exact_master=master,
        exact_source=source,
    )
    session_path = tmp_path / "large.avv"
    state = SessionState(sync_provenance=[prov])
    state.save(session_path)
    sidecar_folder = exact_mapping_dir(session_path)
    stale_npz = sidecar_folder / "exact-sync-stale.npz"
    stale_npz.write_bytes(b"stale")
    keep_note = sidecar_folder / "note.txt"
    keep_note.write_text("keep", encoding="utf-8")
    # Second save reuses existing digest and prunes stale_npz while keeping non-empty dir.
    state.save(session_path)
    assert not stale_npz.exists()
    keep_note.unlink()
    prune_exact_sidecars(sidecar_folder, keep_files=set())
    assert not sidecar_folder.exists()
    prune_exact_sidecars(sidecar_folder, keep_files=set())

    # _reusable_sidecar_digest failure branches.
    assert _reusable_sidecar_digest(tmp_path / "missing.npz") is None
    short_npz = tmp_path / "short.npz"
    np.savez(short_npz, master=np.array([0.0]), source=np.array([0.0]))
    assert _reusable_sidecar_digest(short_npz) is None
    valid_npz = tmp_path / "valid.npz"
    np.savez(valid_npz, master=np.array([0.0, 1.0]), source=np.array([0.5, 1.5]))
    assert _reusable_sidecar_digest(valid_npz, master_c=np.array([0.0, 2.0])) is None
    assert (
        _reusable_sidecar_digest(
            valid_npz, master_c=np.array([0.0, 1.0]), source_c=np.array([0.0, 9.0])
        )
        is None
    )
    corrupt_npz = tmp_path / "corrupt.npz"
    corrupt_npz.write_bytes(b"not a zip")
    assert _reusable_sidecar_digest(corrupt_npz) is None

    # load_exact_sidecars validation branches.
    assert load_exact_sidecars({"sync_provenance": "bad"}, tmp_path) == []
    assert load_exact_sidecars({"sync_provenance": ["bad"]}, tmp_path) == []
    with pytest.raises(ValueError, match="Invalid exact synchronization sidecar"):
        load_exact_sidecars({"sync_provenance": [{"exact_mapping": "bad"}]}, tmp_path)
    with pytest.raises(ValueError, match="Invalid exact synchronization sidecar"):
        load_exact_sidecars(
            {
                "sync_provenance": [
                    {"exact_mapping": {"file": "../escape.npz", "sha256": "0", "count": 2}}
                ]
            },
            tmp_path,
        )


# ── 6. core/document.py & core/commands.py 100% branch coverage ──────


def test_document_and_commands_remaining_branches() -> None:
    class _ExtTarget(FakeTarget):
        def __init__(self) -> None:
            super().__init__()
            self.roi_calibrations: dict[str, Any] = {}

        def set_roi_calibration(self, cam: str, cal: Any) -> None:
            self.roi_calibrations[cam] = cal

    target = _ExtTarget()

    doc = Document()
    doc.session_path = "/tmp/a.avv"
    assert doc.session_path == "/tmp/a.avv"
    assert doc.last_change_time == 0.0
    assert doc.can_redo() is False
    assert doc.undo_label() is None
    assert doc.redo_label() is None

    log_hits: list[int] = []
    dispose_log = doc.observe_log(lambda: log_hits.append(1))
    dispose_dirty = doc.observe_dirty(lambda _d: None)
    doc.mark_dirty()
    assert doc.is_dirty is True
    assert len(log_hits) == 1
    dispose_log()
    dispose_log()
    dispose_dirty()
    dispose_dirty()

    doc.clear()
    c1 = SetSourceMappingCommand(
        "cam1",
        (0.0, 0.0),
        (1.0, 0.0),
        before_evidence=(SimpleNamespace(target_id="cam1"),),
    )
    c1.revert(target)
    c2 = SetSourceMappingCommand("cam1", (1.0, 0.0), (2.0, 0.0))
    assert c1.merge_with("not_a_cmd") is None
    doc.record(c1)
    doc.record(c2)
    doc.record(SetImagingLayoutCommand("img0", {"z": 0}, {"z": 1}))
    assert len(list(doc)) == 2
    assert doc.undo_label() is not None
    doc.mark_saved()
    doc.record(SetVideoLevelsCommand("cam1", {"black": 0.0}, {"black": 0.1}, "black"))
    doc.mark_saved()
    doc.undo(target)
    assert doc.can_redo() is True
    assert doc.redo_label() is not None
    # Diverging while clean_depth > len(_done) forces _evicted = True.
    doc.execute(SetImagingLayoutCommand("img1", {"z": 0}, {"z": 1}), target)
    assert doc.is_dirty is True
    doc.undo(target)

    assert SetImagingViewCommand("i", {}, {}, "a").merge_with("bad") is None
    lvl = SetVideoLevelsCommand("c", {"black": 0.0}, {"black": 0.1}, "black")
    assert "black" in lvl.label
    assert lvl.merge_with("bad") is None
    assert lvl.merge_with(SetVideoLevelsCommand("c", {}, {}, "gamma")) is None
    img_lay = SetImagingLayoutCommand("img1", {"z": 0}, {"z": 1})
    assert "Change axes" in img_lay.label

    assert RelabelMarkerCommand(0, "a", "b").merge_with("bad") is None
    mv_pt = MoveMarkerCommand(0, (0.0, None), (1.0, None))
    mv_rng = MoveMarkerCommand(0, (0.0, 1.0), (1.0, 2.0))
    assert "Move marker" in mv_pt.label and "Adjust range" in mv_rng.label
    assert mv_pt.merge_with("bad") is None
    assert mv_pt.merge_with(MoveMarkerCommand(0, (1.0, None), (2.0, None))) is not None

    # SetChannelGroupVisibleCommand with and without batch set_channels_visible.
    grp_cmd = SetChannelGroupVisibleCommand("s", "EEG", {"c1": True, "c2": False}, False)
    assert "Hide 2 channels" in grp_cmd.label
    grp_cmd.apply(target)
    grp_cmd.revert(target)
    empty_grp = SetChannelGroupVisibleCommand("s", "EEG", {}, True)
    empty_grp.apply(target)
    empty_grp.revert(target)

    batch_calls: list[dict[str, bool]] = []
    batch_target = SimpleNamespace(set_channels_visible=lambda _s, d: batch_calls.append(d))
    grp_cmd.apply(batch_target)  # type: ignore[arg-type]
    grp_cmd.revert(batch_target)  # type: ignore[arg-type]
    assert len(batch_calls) == 2

    # ClearCameraOverlayOverridesCommand, SetTrackedPointCommand, swap & custom marker commands.
    clr_ov = ClearCameraOverlayOverridesCommand("cam1", {"ov1": True})
    assert "Follow View menu" in clr_ov.label
    clr_ov.apply(target)
    clr_ov.revert(target)
    ClearCameraOverlayOverridesCommand("cam1", {}).apply(target)
    ClearCameraOverlayOverridesCommand("cam1", {}).revert(target)

    pt_move = SetTrackedPointCommand("pose", "nose", 3, None, (10.0, 20.0), before_shown_as="old")
    pt_clear = SetTrackedPointCommand("pose", "nose", 3, (10.0, 20.0), None)
    assert "Move nose" in pt_move.label and "Restore predicted" in pt_clear.label
    pt_move.apply(target)
    pt_move.revert(target)
    pt_clear.apply(target)
    pt_clear.revert(target)

    ev = SwapEvent(index=10, group="g", lanes=("a", "b"))
    assert "Undo the a/b swap" in SetIdentitySwapCommand("pose", ev, accepted=False).label
    clr_sw = ClearIdentitySwapsCommand("pose", (ev,))
    assert "Remove 1" in clr_sw.label
    clr_sw.apply(target)
    clr_sw.revert(target)
    ClearIdentitySwapsCommand("pose", ()).apply(target)
    ClearIdentitySwapsCommand("pose", ()).revert(target)

    cm1 = CustomMarker(name="m", frame=0, views=(("cam1", 1.0, 2.0),), xyz=(1.0, 2.0, 3.0))
    cm2 = CustomMarker(name="m", frame=0, views=(("cam1", 2.0, 3.0),), xyz=(2.0, 3.0, 4.0))
    c_add = SetCustomMarkerCommand("m", 0, None, cm1)
    c_mov = SetCustomMarkerCommand("m", 0, cm1, cm2)
    c_del = SetCustomMarkerCommand("m", 0, cm2, None)
    assert "Add 3D" in c_add.label and "Move 3D" in c_mov.label and "Delete 3D" in c_del.label
    c_add.apply(target)
    c_add.revert(target)

    # SetWheelCommand labels, prop selections, and merge_with branches.
    geom = WheelGeometry(
        centre=(0.0, 0.0, 0.0),
        axle=(0.0, 0.0, 1.0),
        zero=(1.0, 0.0, 0.0),
        radius=50.0,
        half_width=10.0,
        bar_count=10,
    )
    fit = WheelFit(geometry=geom, indices=(), residuals=(), spacing_deg=(), parallel_deg=())
    w1 = Wheel(spec=WheelSpec("w", 10), frame=0, clicks=(), fit=fit, bar_diameter=2.0)
    w2 = Wheel(spec=WheelSpec("w", 10), frame=0, clicks=(), fit=fit, bar_diameter=3.0)
    w3 = Wheel(spec=WheelSpec("w", 10), frame=0, clicks=(), fit=fit, bar_diameter=4.0)
    w_other = Wheel(spec=WheelSpec("w", 12), frame=0, clicks=(), fit=fit, bar_diameter=3.0)
    assert "Add wheel" in SetWheelCommand("w", None, w1).label
    assert "Remove wheel" in SetWheelCommand("w", w1, None).label
    assert "Change wheel" in SetWheelCommand("w", w1, w2).label

    wc_sel = SetWheelCommand(
        "w", None, w1, before_prop_selection={"a": 1}, after_prop_selection={"a": 2}
    )
    wc_sel.apply(target)
    wc_sel.revert(target)
    wc1 = SetWheelCommand("w", w1, w2)
    wc2 = SetWheelCommand("w", w2, w3)
    wc1.apply(target)
    wc1.revert(target)
    assert wc1.merge_with("bad") is None
    assert wc_sel.merge_with(wc2) is None
    assert wc1.merge_with(SetWheelCommand("w", w1, w3)) is None
    assert wc1.merge_with(SetWheelCommand("w", w2, w_other)) is None
    assert wc1.merge_with(SetWheelCommand("w", w2, w2)) is None
    assert wc1.merge_with(wc2) is not None

    # Physical prop, ladder step contexts, source removal, ROI calibration, and reset branches.
    lad = Ladder(name="lad", steps=())
    pc = SetPhysicalPropCommand(
        "lad", None, lad, "Add ladder", before_prop_selection={}, after_prop_selection={"lad": {}}
    )
    pc.apply(target)
    pc.revert(target)

    step = LadderStep(
        step_id="s1",
        label="Rung 1",
        points=(LadderPoint(clicks=(StepClick("cam1", 0, 1.0, 2.0),)),),
    )
    ctx_target = SimpleNamespace(calls=[])
    ctx_target.set_ladder_step = lambda *a, **kw: ctx_target.calls.append((a, kw))
    sc_ctx = SetLadderStepCommand(
        "lad", "s1", None, step, "Step", contexts=(PropContext(), PropContext())
    )
    sc_ctx.apply(ctx_target)  # type: ignore[arg-type]
    sc_ctx.revert(ctx_target)  # type: ignore[arg-type]
    assert len(ctx_target.calls) == 2

    rm_src = RemoveSourceCommand(
        SourceRecord("cam1", "/cam1.mp4", "video"),
        before_prop_selection={"a": 1},
        after_prop_selection={},
    )
    rm_src.apply(target)
    rm_src.revert(target)

    roi_cal_cmd = SetROICalibrationCommand("cam1", None, "cal_obj")
    roi_cal_cmd.apply(target)
    roi_cal_cmd.revert(target)

    ResetSessionCommand(snapshot=None).revert(target)


# ── 7. core/source.py 100% branch coverage ───────────────────────────


def test_source_helpers_and_default_abc_methods(tmp_path: Path) -> None:
    assert display_unit(" dimensionless ") == ""
    assert display_unit("uV") == "µV"
    assert display_unit("Hz") == "Hz"

    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    assert container_of(plain_dir / "missing.bin") is None
    assert not source_exists(plain_dir / "missing.bin")

    nwb_file = tmp_path / "session.nwb"
    nwb_file.write_bytes(b"123456")
    inner_obj = nwb_file / "acquisition" / "TwoPhoton"
    assert container_of(inner_obj) == nwb_file
    assert source_exists(inner_obj)

    zarr_dir = tmp_path / "rec.zarr"
    (zarr_dir / "sub").mkdir(parents=True)
    (zarr_dir / "zarr.json").write_text("{}", encoding="utf-8")
    (zarr_dir / "sub" / ".zgroup").write_text("{}", encoding="utf-8")
    (zarr_dir / "sub" / "chunk").write_bytes(b"abcd")
    assert container_of(zarr_dir / "sub" / "missing_leaf") == zarr_dir

    assert (
        source_display_name("trialA/joined_trials", with_qualifier=True) == "trialA (joined trials)"
    )
    assert source_display_name("trialA/joined_trials", with_qualifier=False) == "trialA"
    assert source_display_name("cam0.mp4") == "cam0.mp4"

    assert source_size_bytes(None) == 0
    assert source_size_bytes("https://dandiarchive.org/file.nwb") == 0
    assert source_size_bytes(plain_dir / "missing.bin") == 0
    assert source_size_bytes(inner_obj) == 6
    link_file = tmp_path / "remote.nwb-link"
    link_file.write_text("{}", encoding="utf-8")
    assert source_size_bytes(link_file) == 0
    assert source_size_bytes(zarr_dir) > 0

    class _MinSession(SessionSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def scan(self, path: Path, registry: Any) -> SessionLayout:
            return SessionLayout()

    class _MinTS(TimeSeriesSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict[str, Any]) -> None:
            pass

        def channels(self) -> list[ChannelInfo]:
            return []

        def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
            yield from ()

    class _MinVid(VideoSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict[str, Any]) -> None:
            pass

        def needs_conversion(self) -> bool:
            return False

        def prepare(self, progress_cb: Callable[[float], None]) -> Path:
            return tmp_path

        def media_path(self) -> Path:
            return tmp_path

        def start_time(self) -> float | None:
            return None

        def time_bounds(self) -> tuple[float, float]:
            return (0.0, 1.0)

        def frame_times(self) -> np.ndarray | None:
            return None

        def fps(self) -> float:
            return 30.0

        def label(self) -> str:
            return "v"

    class _MinTrig(TriggerSource):
        @classmethod
        def can_open(cls, path: Path) -> float:
            return 0.0

        def open(self, path: Path, config: dict[str, Any]) -> None:
            pass

        def trains(self) -> list[str]:
            return []

        def kind_of(self, train_id: str) -> str:
            return ""

        def read_train(self, train_id: str) -> tuple[np.ndarray, np.ndarray | None]:
            return np.zeros(0), None

    assert _MinSession().scan_together([], [], None) is None
    ts = _MinTS()
    assert ts.messages() == []
    assert ts.is_frame_indexed() is False
    assert _MinTS.pose_roles() == ()
    assert ts.pose_schema() is None
    vid = _MinVid()
    assert vid.prepare_is_atomic() is False
    assert vid.exact_time_mapping() is None
    trig = _MinTrig()
    assert _MinTrig.suggest_trains(tmp_path) == []
    assert trig.target_hint("t") == ""
