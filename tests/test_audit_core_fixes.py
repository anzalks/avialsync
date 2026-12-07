"""Regression tests for core audit fixes (Slice 1)."""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path

import numpy as np
import pytest

from avialsync.core import (
    artifact_io,
    cache_leases,
    identity_sidecar,
    physical_props,
    point_edit_sidecar,
    prop_file,
    session_io,
)
from avialsync.core.calibration import (
    Calibration,
    CameraModel,
    fit_camera,
    parse_calibration,
    triangulate,
    write_calibration,
)
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.columns import RegularTimes, ScaledColumn
from avialsync.core.commands import (
    ClearCameraOverlayOverridesCommand,
    SetOverlayVisibleCommand,
    SetSourceMappingCommand,
    SetTrackedPointCommand,
)
from avialsync.core.document import Document
from avialsync.core.drift import MS_PER_HOUR
from avialsync.core.errors import CalibrationError, ExportError, PropModelError, SyncEvidenceError
from avialsync.core.identity_swaps import SwapEvent, SwapGroup
from avialsync.core.inspection import IntegrityFlags
from avialsync.core.physical_props import (
    Ladder,
    LadderPoint,
    LadderStep,
    RungPattern,
    StepClick,
)
from avialsync.core.point_edit_sidecar import Correction
from avialsync.core.pose_header import PoseHeader, read_pose_header
from avialsync.core.prop_tracking_eval import evaluate_prop_3d
from avialsync.core.prop_tracking_kinematics import finite_gradient, quaternion_angular_speed
from avialsync.core.prop_tracking_selection import (
    PropTrackingConfig,
    PropTrackingSelectionStore,
    prop_features_for,
)
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.session import SessionState, SyncProvenance, exact_mapping_dir
from avialsync.core.timeline import TimeMap, _interp_scalar
from avialsync.core.toml_format import toml_key, toml_value
from avialsync.core.trials import TimeWarp, _empty_stretches
from avialsync.core.triggers import TriggerKind, extract_pulses
from avialsync.core.wheel import EndClick, Wheel, WheelFit, WheelGeometry, WheelSpec


class _FakeTarget:
    def __init__(self) -> None:
        self.mappings: dict[str, tuple[float, float]] = {}
        self.overlays: list[tuple[str, str | None, bool | None]] = []
        self.points: list[tuple[str, str, int, tuple[float, float] | None, str]] = []

    def set_source_mapping(self, source_id: str, offset: float, drift_ms_per_hour: float) -> None:
        self.mappings[source_id] = (offset, drift_ms_per_hour)

    def set_overlay_visible(
        self, overlay_id: str, camera: str | None, visible: bool | None
    ) -> None:
        self.overlays.append((overlay_id, camera, visible))

    def set_tracked_point(
        self,
        source_id: str,
        point: str,
        index: int,
        position: tuple[float, float] | None,
        shown_as: str = "",
    ) -> None:
        self.points.append((source_id, point, index, position, shown_as))


def test_document_stays_dirty_when_diverging_from_saved_redo_branch() -> None:
    doc = Document()
    target = _FakeTarget()
    c1 = SetSourceMappingCommand("a.mp4", (0.0, 0.0), (1.0, 0.0))
    c2 = SetSourceMappingCommand("b.mp4", (0.0, 0.0), (2.0, 0.0))
    doc.execute(c1, target)  # type: ignore[arg-type]
    doc.execute(c2, target)  # type: ignore[arg-type]
    doc.mark_saved()
    assert not doc.is_dirty

    doc.undo(target)  # type: ignore[arg-type]
    assert doc.is_dirty

    # Diverging at depth 1 discards the saved depth-2 state; reaching depth 2
    # again must NOT report clean, nor merge into the pre-undo command c1.
    m1 = SetSourceMappingCommand("a.mp4", (1.0, 0.0), (3.0, 0.0))
    doc.execute(m1, target)  # type: ignore[arg-type]
    assert len(doc) == 2
    assert doc.is_dirty

    m2 = SetSourceMappingCommand("a.mp4", (3.0, 0.0), (4.0, 0.0))
    doc.execute(m2, target)  # type: ignore[arg-type]
    assert len(doc) == 2
    assert doc.is_dirty

    doc.undo(target)  # type: ignore[arg-type]
    assert doc.is_dirty

    # Diverging above an earlier save point keeps that save point reachable.
    doc.mark_saved()
    assert not doc.is_dirty
    doc.execute(c2, target)  # type: ignore[arg-type]
    doc.execute(SetSourceMappingCommand("c.mp4", (0.0, 0.0), (1.0, 0.0)), target)  # type: ignore[arg-type]
    doc.undo(target)  # type: ignore[arg-type]
    doc.execute(SetSourceMappingCommand("d.mp4", (0.0, 0.0), (1.0, 0.0)), target)  # type: ignore[arg-type]
    doc.undo(target)  # type: ignore[arg-type]
    doc.undo(target)  # type: ignore[arg-type]
    assert not doc.is_dirty


def test_overlay_and_point_commands_preserve_prior_inheritance_and_provenance() -> None:
    target = _FakeTarget()
    cmd_inherit = SetOverlayVisibleCommand(
        "timestamp",
        False,
        camera="cam1.mp4",
        display_name="Timestamp",
        before_override=None,
        has_before_override=True,
    )
    cmd_inherit.apply(target)  # type: ignore[arg-type]
    cmd_inherit.revert(target)  # type: ignore[arg-type]
    assert target.overlays == [("timestamp", "cam1.mp4", False), ("timestamp", "cam1.mp4", None)]

    target.overlays.clear()
    cmd_legacy = SetOverlayVisibleCommand("timestamp", True, camera="cam1.mp4")
    cmd_legacy.revert(target)  # type: ignore[arg-type]
    assert target.overlays == [("timestamp", "cam1.mp4", False)]

    target.overlays.clear()
    clear_cmd = ClearCameraOverlayOverridesCommand(
        "cam1.mp4",
        {"timestamp": False, "frame_number": True},
        display_name="Cam 1",
    )
    assert "Cam 1" in clear_cmd.label
    assert "this camera" in ClearCameraOverlayOverridesCommand("cam1.mp4", {}).label
    clear_cmd.apply(target)  # type: ignore[arg-type]
    clear_cmd.revert(target)  # type: ignore[arg-type]
    assert target.overlays == [
        ("timestamp", "cam1.mp4", None),
        ("frame_number", "cam1.mp4", None),
        ("timestamp", "cam1.mp4", False),
        ("frame_number", "cam1.mp4", True),
    ]

    pt_cmd = SetTrackedPointCommand(
        "pose.csv",
        "mouse_1_snout",
        10,
        before=(1.0, 2.0),
        after=(3.0, 4.0),
        shown_as="mouse_2_snout",
        before_shown_as="mouse_1_snout",
    )
    pt_cmd.apply(target)  # type: ignore[arg-type]
    pt_cmd.revert(target)  # type: ignore[arg-type]
    assert target.points[-1] == ("pose.csv", "mouse_1_snout", 10, (1.0, 2.0), "mouse_1_snout")


def test_pose_header_preserves_underscored_individuals_and_quoted_csv(tmp_path: Path) -> None:
    quoted = tmp_path / "quoted_pose.csv"
    with open(quoted, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, quoting=csv.QUOTE_ALL)
        writer.writerow(["scorer", "DLC_model", "DLC_model", "DLC_model", "DLC_model"])
        writer.writerow(["individuals", "mouse_1", "mouse_1", "mouse_2", "mouse_2"])
        writer.writerow(["bodyparts", "left_ear", "left_ear", "left_ear", "left_ear"])
        writer.writerow(["coords", "x", "y", "x", "y"])
        writer.writerow(["0", "10.0", "20.0", "30.0", "40.0"])

    header = read_pose_header(quoted)
    assert header is not None
    schema = header.pose_schema()
    assert [(pt.individual, pt.bodypart, pt.name) for pt in schema.points] == [
        ("mouse_1", "left_ear", "mouse_1_left_ear"),
        ("mouse_2", "left_ear", "mouse_2_left_ear"),
    ]

    # Direct construction without raw lines still falls back to _split_point.
    synthetic = PoseHeader(
        rows=4,
        lines=(),
        columns=(("", ""), ("mouse1_snout", "x"), ("mouse1_snout", "y")),
        multi_animal=True,
    )
    assert synthetic.pose_schema().points[0].individual == "mouse1"

    bad_csv = tmp_path / "unclosed_quote.csv"
    bad_csv.write_text('scorer,"unclosed\nbodyparts,nose\ncoords,x\n', encoding="utf-8")
    assert read_pose_header(bad_csv) is None


def test_scaled_column_endianness_and_regular_times_overflow() -> None:
    for dtype in ("<i2", ">i2", "<u2", ">u2"):
        values = [0, 1, 256, 1234] if "u" in dtype else [-32768, -256, -1, 0, 1, 256, 32767]
        raw = np.asarray(values, dtype=dtype)
        col = ScaledColumn(raw, scales=(0.25,), offset=1.5, dtype=np.float64)
        expected = col[:]
        looked_up = [col[idx] for idx in range(len(values))]
        looked_up_cached = [col[idx] for idx in range(len(values))]
        np.testing.assert_allclose(looked_up, expected)
        np.testing.assert_allclose(looked_up_cached, expected)

    grid = RegularTimes(0.0, 30_000.0, 100)
    assert grid.searchsorted(1e307) == 100
    assert grid.searchsorted(-1e307) == 0
    assert grid.searchsorted(0.001) == 30


def test_pyramid_value_at_gap_boundaries_and_mapped_exact_chunks(tmp_path: Path) -> None:
    pdir = tmp_path / "pyr"
    pdir.mkdir()
    times = np.array([0.0, 0.01, 0.02, 10.0, 10.01, 10.02], dtype=np.float64)
    values = np.array([1.0, 2.0, 3.0, 40.0, 50.0, 60.0], dtype=np.float64)
    PyramidBuilder(pdir, "ch").build_and_save(times, values)
    reader = PyramidReader(pdir, "ch")
    try:
        # Exact timestamp right before a gap IS a recorded sample.
        assert reader.value_at(0.02) == pytest.approx(3.0)
        # Both halves of the (0.02, 10.0) gap return NaN.
        assert np.isnan(reader.value_at(1.0))
        assert np.isnan(reader.value_at(9.5))
        # Interior non-gap comparisons on both halves.
        assert reader.value_at(0.012) == pytest.approx(2.0)
        assert reader.value_at(0.018) == pytest.approx(3.0)
    finally:
        reader.close()

    edir = tmp_path / "exact_pyr"
    edir.mkdir()
    src_t = np.array([0.0, 1.0, 2.0, 3.0, 4.0], dtype=np.float64)
    PyramidBuilder(edir, "sig").build_and_save(src_t, src_t * 10.0)
    tmap = TimeMap()
    assert tmap.exact_source_bounds() is None
    tmap.set_exact_mapping(np.array([101.0, 102.0, 103.0]), np.array([1.0, 2.0, 3.0]))
    assert tmap.exact_source_bounds() == (1.0, 3.0)

    mapped = MappedChannelReader(PyramidReader(edir, "sig"), tmap)
    try:
        assert np.isnan(mapped.value_at(99.0))
        assert mapped.value_at(102.0) == pytest.approx(20.0)

        chunks = list(mapped.iter_raw_chunks(chunk_size=2))
        all_master_t = np.concatenate([c[0] for c in chunks])
        np.testing.assert_allclose(all_master_t, [101.0, 102.0, 103.0])

        gap_chunks = list(mapped.iter_raw_chunks_with_gaps(chunk_size=2, t0=100.0, t1=104.0))
        np.testing.assert_allclose(
            np.concatenate([c[0] for c in gap_chunks]),
            [101.0, 102.0, 103.0],
        )
    finally:
        mapped.source_reader.close()


def test_timeline_and_timewarp_edge_cases() -> None:
    xp = np.array([0.0, 1.0])
    fp = np.array([10.0, 20.0])
    assert np.isnan(_interp_scalar(float("nan"), xp, fp))

    bad_record = {
        "mapping_version": 1,
        "kind": "affine",
        "offset_seconds": 0.0,
        "drift_ms_per_hour": -MS_PER_HOUR,
        "base_offset_seconds": 0.0,
        "reference_seconds": 0.0,
    }
    with pytest.raises(SyncEvidenceError):
        TimeMap.from_record(bad_record)

    assert _empty_stretches(10.0, 10.5, np.array([]), 1.0) == []
    assert _empty_stretches(10.0, 25.0, np.array([]), 1.0) == [(10.0, 25.0)]

    warp = TimeWarp([(10.0, 20.0), (15.0, 25.0), (26.0, 30.0)])
    assert warp.gaps == ((10.0, 25.0), (26.0, 30.0))
    # First break at v=10.0, second break at v=11.0 (1.0 s trial between them).
    assert warp.to_master(9.5, snap=1.0) == pytest.approx(25.0)
    assert warp.to_master(10.2, snap=1.0) == pytest.approx(25.2)
    assert warp.to_master(10.8, snap=1.0) == pytest.approx(30.0)
    assert warp.to_master(15.0, snap=1.0) == pytest.approx(34.0)


def test_removed_prop_tombstone_allows_different_prop_kind_reuse(tmp_path: Path) -> None:
    geom = WheelGeometry(
        centre=(0.0, 0.0, 0.0),
        axle=(0.0, 0.0, 1.0),
        zero=(1.0, 0.0, 0.0),
        radius=10.0,
        half_width=3.0,
        bar_count=8,
    )
    wheel = Wheel(
        spec=WheelSpec(name="arena_prop", bar_count=8),
        frame=0,
        clicks=(EndClick(0, "left", (("cam0", 10.0, 20.0), ("cam1", 12.0, 22.0))),),
        fit=WheelFit(
            geometry=geom,
            indices=(0,),
            residuals=(),
            spacing_deg=(0.0,),
            parallel_deg=(0.0,),
        ),
    )
    prop_file.write_prop(tmp_path, wheel)
    ladder = Ladder(
        name="arena_prop",
        steps=(LadderStep("s0", "Step", (LadderPoint((StepClick("cam0", 0, 1.0, 2.0),)),)),),
    )
    with pytest.raises(PropModelError):
        prop_file.write_prop(tmp_path, ladder)

    prop_file.write_removed(tmp_path, "arena_prop", kind="wheel")
    written = prop_file.write_prop(tmp_path, ladder)
    props, issues = prop_file.read_props(tmp_path)
    assert written.is_file() and not issues and isinstance(props[0], Ladder)

    # Exact-case future-version sidecar on disk is refused on case-sensitive filesystems too.
    (tmp_path / "future_prop.toml").write_text(
        '[prop]\nversion = 99\nkind = "ladder"\nname = "future"\n',
        encoding="utf-8",
    )
    with pytest.raises(PropModelError):
        prop_file.write_prop(tmp_path, Ladder(name="future"))


def test_session_io_defaults_sidecar_isolation_and_validation(tmp_path: Path) -> None:
    assert exact_mapping_dir(tmp_path / "trial.avv") == tmp_path / "trial_avv_sync"
    assert exact_mapping_dir(tmp_path / "trial.json") == tmp_path / "trial_json_sync"
    assert exact_mapping_dir(tmp_path / "trial") == tmp_path / "trial_avv_sync"

    parsed = SessionState.from_dict({"version": 10, "sensors": [{"path": "/tmp/pose.csv"}]})
    assert parsed.sensors[0].tracking_overlay_visible is True

    master = np.linspace(0.0, 10.0, 600)
    source = np.linspace(1.0, 11.0, 600)
    prov = SyncProvenance(
        reference_id="ref",
        target_id="tgt",
        offset=1.0,
        drift_ms_per_hour=0.0,
        rms_residual=0.0,
        max_residual=0.0,
        matched_count=600,
        rejected_count=0,
        tolerance=0.01,
        exact_master=master.tolist(),
        exact_source=source.tolist(),
    )
    avv = tmp_path / "s.avv"
    SessionState(sync_provenance=[prov]).save(avv)
    sidecar = next(exact_mapping_dir(avv).glob("exact-sync-*.npz"))

    # Directory at mapping_path hits OSError branch in _reusable_sidecar_digest.
    dir_path = tmp_path / "as_dir.npz"
    dir_path.mkdir()
    assert session_io._reusable_sidecar_digest(dir_path, master, source) is None
    dir_file = tmp_path / "unreadable.npz"
    dir_file.write_bytes(b"abc")
    # Corrupted or mismatched sidecar on disk is overwritten cleanly on re-save.
    np.savez_compressed(sidecar, master=master, source=source + 1.0)
    assert session_io._reusable_sidecar_digest(sidecar, master, source) is None
    sidecar.write_bytes(b"not-a-zip")
    assert session_io._reusable_sidecar_digest(sidecar, master, source) is None
    SessionState(sync_provenance=[prov]).save(avv)
    assert len(SessionState.load(avv).sync_provenance[0].exact_master) == 600

    # Non-dict exact_mapping, path traversal, and BadZipFile are rejected cleanly.
    with pytest.raises(ValueError, match="Invalid exact synchronization sidecar"):
        session_io.load_exact_sidecars({"sync_provenance": [{"exact_mapping": "bad"}]}, tmp_path)

    outside = tmp_path.parent / "outside_sidecar.npz"
    try:
        outside.write_bytes(b"x")
        digest = hashlib.sha256(b"x").hexdigest()
        traversal = {
            "sync_provenance": [
                {"exact_mapping": {"file": "../outside_sidecar.npz", "sha256": digest, "count": 2}}
            ]
        }
        with pytest.raises(ValueError, match="Invalid exact synchronization sidecar"):
            session_io.load_exact_sidecars(traversal, tmp_path)
    finally:
        outside.unlink(missing_ok=True)

    bad_npz = tmp_path / "corrupt.npz"
    bad_npz.write_bytes(b"not-a-valid-npz")
    bad_digest = hashlib.sha256(bad_npz.read_bytes()).hexdigest()
    corrupt_data = {
        "sync_provenance": [
            {"exact_mapping": {"file": "corrupt.npz", "sha256": bad_digest, "count": 2}}
        ]
    }
    with pytest.raises(ValueError, match="Invalid exact synchronization sidecar"):
        session_io.load_exact_sidecars(corrupt_data, tmp_path)


def test_point_and_identity_sidecars_escape_commas_and_quotes(tmp_path: Path) -> None:
    pose = tmp_path / "pose.csv"
    pose.write_text("scorer,m\nbodyparts,p\ncoords,x\n0,1\n", encoding="utf-8")

    corrections = [
        Correction(frame=5, bodypart='arm, "left"', x=12.5, y=34.0, shown_as='arm, "right"')
    ]
    point_edit_sidecar.write(pose, corrections)
    loaded_corr = point_edit_sidecar.read(pose)
    assert loaded_corr is not None and loaded_corr.entries == corrections

    group = SwapGroup(
        name='pair, "A"',
        lanes=('mouse, "1"', "mouse, 2"),
        parts=("ear, L",),
        members=(('mouse, "1"', "ear, L", "m1_ear"), ("mouse, 2", "ear, L", "m2_ear")),
    )
    events = [SwapEvent(index=12, group=group.name, lanes=group.lanes, parts=group.parts)]
    identity_sidecar.write(pose, events, [group])
    loaded_swaps = identity_sidecar.read(pose)
    assert loaded_swaps is not None and loaded_swaps.events == events


def _solved_pt(xyz: tuple[float, float, float]) -> LadderPoint:
    return LadderPoint(
        clicks=(StepClick("c0", 0, 1.0, 1.0), StepClick("c1", 0, 2.0, 2.0)),
        xyz=xyz,
        error_px=0.1,
    )


def test_prop_tracking_feature_dedup_forget_camera_and_gap_gradients() -> None:
    geom = WheelGeometry(
        centre=(0.0, 0.0, 0.0),
        axle=(0.0, 0.0, 1.0),
        zero=(1.0, 0.0, 0.0),
        radius=5.0,
        half_width=2.0,
        bar_count=4,
    )
    wheel = Wheel(
        spec=WheelSpec(name="w", bar_count=4),
        frame=0,
        clicks=(EndClick(0, "left", (("c0", 1.0, 2.0), ("c1", 3.0, 4.0))),),
        fit=WheelFit(
            geometry=geom,
            indices=(-1, 4),
            residuals=(),
            spacing_deg=(0.0, 0.0),
            parallel_deg=(0.0, 0.0),
        ),
    )
    by_id = {s.feature_id: s for s in prop_features_for(wheel)}
    assert by_id["bar_3_left"].clicked_reference and by_id["bar_0_left"].clicked_reference

    ladder = Ladder(
        name="L",
        steps=(
            LadderStep("s0", "Rung left", (_solved_pt((0.0, 0.0, 10.0)),)),
            LadderStep(
                "s1",
                "Rung",
                (_solved_pt((0.0, -5.0, 10.0)), _solved_pt((10.0, -5.0, 10.0))),
            ),
            LadderStep("s2", "Est step 2", (_solved_pt((20.0, 0.0, 10.0)),)),
            LadderStep("s3", "StepEnd", (_solved_pt((40.0, 0.0, 10.0)),)),
        ),
        pattern=RungPattern(first="s2", second="s3", count=3, between_endpoints=True),
    )
    specs = prop_features_for(ladder)
    fids = [s.feature_id for s in specs]
    assert len(fids) == len(set(fids))
    assert "rung_left" in fids and "rung_left_2" in fids
    assert "est_step_2" in fids and "est_step_2_2" in fids
    evaluated = evaluate_prop_3d(ladder, np.array([0]), np.array([0.0]))
    assert set(evaluated.features_xyz) == set(fids)

    rung_ladder = Ladder(
        name="RungL",
        steps=(
            LadderStep(
                "r0",
                "Start",
                (_solved_pt((0.0, -5.0, 10.0)), _solved_pt((0.0, 5.0, 10.0))),
            ),
            LadderStep(
                "r1",
                "End",
                (_solved_pt((20.0, -5.0, 10.0)), _solved_pt((20.0, 5.0, 10.0))),
            ),
        ),
        pattern=RungPattern(first="r0", second="r1", count=3, between_endpoints=True),
    )
    rung_fids = [s.feature_id for s in prop_features_for(rung_ladder)]
    assert "est_rung_2_left" in rung_fids and "est_rung_2_right" in rung_fids

    store = PropTrackingSelectionStore()
    notified: list[int] = []
    store.observe(lambda: notified.append(1))
    store.forget_camera("")
    store.forget_camera("cam1")
    store.apply_snapshot(
        {
            "p_all": (("centre",), None, True),
            "p_other": (None, ("3d", "cam2"), True),
            "p_cam1": (None, ("3d", "cam1"), True),
        }
    )
    notified.clear()
    store.forget_camera("cam_missing")
    assert not notified
    store.forget_camera("cam1")
    assert notified == [1]
    assert store.config_for("p_cam1") == PropTrackingConfig(targets=("3d",))

    times = np.array([0.0, 0.01, 0.02, 60.0, 60.01, 60.02])
    vals = np.array([0.0, 1.0, 2.0, 100.0, 101.0, 102.0])
    grad = finite_gradient(vals, times)
    # Neither sample 2 nor sample 3 bridges the 100-unit jump across the 60 s gap.
    np.testing.assert_allclose(grad, [100.0, 100.0, 100.0, 100.0, 100.0, 100.0])

    isolated_t = np.array([0.0, 0.01, 0.02, 30.0, 60.0, 60.01])
    isolated_v = np.array([0.0, 1.0, 2.0, 50.0, 100.0, 101.0])
    assert np.isnan(finite_gradient(isolated_v, isolated_t)[3])

    quats = np.tile(np.array([1.0, 0.0, 0.0, 0.0]), (6, 1))
    quats[3:] = np.array([0.0, 0.0, 0.0, 1.0])
    q_speed = quaternion_angular_speed(quats, times)
    np.testing.assert_allclose(q_speed, np.zeros(6), atol=1e-9)


def test_toml_calibration_and_triangulation_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert toml_key("plain_key-1") == "plain_key-1"
    assert toml_key("spaced key.1") == '"spaced key.1"'
    assert "\\u007f" in toml_value("del\x7fchar")

    cam0 = CameraModel(
        name="c0",
        size=(640, 480),
        matrix=np.array([[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]]),
        rotation=np.zeros(3),
        translation=np.array([0.0, 0.0, 10.0]),
    )
    cam1 = CameraModel(
        name="c1",
        size=(640, 480),
        matrix=cam0.matrix.copy(),
        rotation=np.zeros(3),
        translation=np.array([5.0, 0.0, 10.0]),
    )
    cal = Calibration(cameras=(cam0, cam1), metadata={"created by": "unit\x7ftest"})
    cal_path = write_calibration(tmp_path / "calibration.toml", cal)
    reloaded = parse_calibration(cal_path.read_text(encoding="utf-8"), cal_path)
    assert reloaded.metadata == {"created by": "unit\x7ftest"}

    raw_toml = cal_path.read_text(encoding="utf-8").split("[metadata]", 1)[0]
    bad_meta = 'metadata = "oops"\n\n' + raw_toml
    with pytest.raises(CalibrationError, match="TOML table"):
        parse_calibration(bad_meta)

    # Parallel rays looking straight ahead from two translated cameras have w == 0.
    with pytest.raises(CalibrationError, match="parallel or degenerate"):
        triangulate([(cam0, (320.0, 240.0)), (cam1, (320.0, 240.0))])

    # LadderPoint.resolved converts CalibrationError from triangulate into invalid_solution.
    pt = LadderPoint((StepClick("c0", 0, 320.0, 240.0), StepClick("c1", 0, 350.0, 240.0)))
    monkeypatch.setattr(
        physical_props,
        "triangulate",
        lambda _views: (_ for _ in ()).throw(CalibrationError("degenerate")),
    )
    assert pt.resolved({"c0": cam0, "c1": cam1}).issue == "invalid_solution"

    # Degenerate zero-spread points and LinAlgError in fit_camera raise CalibrationError.
    with pytest.raises(CalibrationError, match="collinear or identical"):
        fit_camera("c0", (640, 480), np.zeros((60, 3)), np.zeros((60, 2)))

    rng = np.random.default_rng(7)
    world = rng.uniform(-5.0, 5.0, size=(60, 3))
    world[:, 2] += 20.0
    pixels = cam0.project(world)
    monkeypatch.setattr(
        np.linalg,
        "qr",
        lambda _a: (_ for _ in ()).throw(np.linalg.LinAlgError("singular")),
    )
    with pytest.raises(CalibrationError, match="Degenerate camera geometry"):
        fit_camera("c0", (640, 480), world, pixels)


def test_inspection_cache_leases_triggers_and_windows_reserved_names(tmp_path: Path) -> None:
    flags = IntegrityFlags(frames_dropped=True)
    assert "Dropped frames detected" in flags.flag_labels()

    sources = tmp_path / "sources"
    entry_a = sources / "entry_a"
    edited_a = entry_a / "edited" / "gen1"
    entry_b = sources / "entry_b"
    edited_a.mkdir(parents=True)
    entry_b.mkdir(parents=True)

    pin_b = cache_leases.pin_reader_directory(entry_b)
    assert pin_b is not None
    try:
        # Pinning sibling entry_b must not mark parent folder `tmp_path` as an edited generation!
        assert not cache_leases.cache_entry_pinned(tmp_path)
        assert cache_leases.cache_entry_pinned(entry_b)
    finally:
        pin_b.close()

    pin_ed = cache_leases.pin_reader_directory(edited_a)
    assert pin_ed is not None
    try:
        assert cache_leases.cache_entry_pinned(entry_a)
    finally:
        pin_ed.close()

    # Isolated finite HIGH sample flanked by two gaps counts as incomplete.
    train = extract_pulses(
        [(np.array([0.0, 1.0, 2.0]), np.array([0.0, 5.0, 0.0]), np.array([True, True, False]))],
        source_id="ttl",
        kind=TriggerKind.FRAME_STROBE,
    )
    assert train.count == 0 and train.incomplete_count == 1

    # Windows device name with multiple extensions is rejected on all platforms.
    with pytest.raises(ExportError, match="not a portable file name"):
        artifact_io.publish(
            tmp_path / "CON.tar.gz",
            lambda p: p.write_text("x", encoding="utf-8"),
            kind="session",
        )

    # Mismatched or too-short stored arrays inside an existing exact-sync sidecar force rewrite.
    npz_path = tmp_path / "tampered.npz"
    m_arr = np.array([0.0, 1.0, 2.0], dtype=np.float64)
    s_arr = np.array([10.0, 11.0, 12.0], dtype=np.float64)
    np.savez_compressed(npz_path, master=m_arr, source=s_arr)
    assert session_io._reusable_sidecar_digest(npz_path, m_arr + 1.0, s_arr) is None
    assert session_io._reusable_sidecar_digest(npz_path, m_arr, s_arr + 1.0) is None
    assert session_io._reusable_sidecar_digest(npz_path, m_arr, s_arr) is not None
    short_npz = tmp_path / "short.npz"
    np.savez_compressed(short_npz, master=np.array([0.0]), source=np.array([0.0]))
    assert session_io._reusable_sidecar_digest(short_npz) is None
