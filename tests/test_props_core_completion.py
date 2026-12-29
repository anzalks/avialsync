"""Ground-truth unit tests for Track 1 physical props core, optical, and loader completion."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path

import numpy as np
import pytest

import avialsync.core.ball_fit as bfit
import avialsync.core.belt_rollers as br
import avialsync.core.optical_prop_kinematics as opk
import avialsync.core.physical_animal_form as paf
import avialsync.core.physical_pose_export as ppe
import avialsync.core.physical_props as pp
import avialsync.core.prop_feature_catalog as pfc
import avialsync.core.prop_file as pfile
import avialsync.core.prop_tracking_eval as pte
import avialsync.core.roi_calibration as rc
import avialsync.core.visual_prop_tracking as vpt
from avialsync.core.arena_props import ArenaProp
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError
from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.timeline import TimeMap
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.optical_prop_worker import OpticalBallTask, OpticalBeltTask, OpticalPropWorker
from avialsync.engine.physical_pose_job import (
    DerivedPhysicalPoseWorker,
    PhysicalMappedPoseJob,
    evaluate_physical_pose_job,
)
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.loaders.csv_loader import CSVLoader


def _make_cam(
    name: str = "camA",
    *,
    tx: float = 0.0,
    ty: float = 0.0,
    tz: float = 400.0,
    ry: float = 0.0,
    fx: float = 360.0,
    cx: float = 120.0,
    cy: float = 120.0,
    dist: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0),
) -> CameraModel:
    return CameraModel(
        name=name,
        size=(int(2 * cx), int(2 * cy)),
        matrix=np.array([[fx, 0.0, cx], [0.0, fx, cy], [0.0, 0.0, 1.0]], dtype=np.float64),
        distortions=np.asarray(dist, dtype=np.float64),
        rotation=np.array([0.0, ry, 0.0], dtype=np.float64),
        translation=np.array([tx, ty, tz], dtype=np.float64),
    )


def _qrot(q: pp.UnitQuaternion) -> np.ndarray:
    w, x, y, z = q.w, q.x, q.y, q.z
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def test_ball_fit_3d_2d_and_camera_circle_contracts() -> None:
    s2 = bfit.fit_ball_3d([(10.0, -5.0, 30.0), (10.0, -5.0, 55.0)])
    assert s2.centre == pytest.approx((10.0, -5.0, 30.0)) and s2.radius == pytest.approx(25.0)
    true_c, true_r = np.array([15.0, -20.0, 60.0]), 35.0
    dirs = [
        (1.0, 0.0, 0.0),
        (-1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, -1.0, 0.0),
        (0.0, 0.0, 1.0),
        (0.57735027, 0.57735027, -0.57735027),
    ]
    pts6 = [tuple(float(v) for v in (true_c + true_r * np.asarray(d))) for d in dirs]
    s6 = bfit.fit_ball_3d(pts6)
    assert s6.centre == pytest.approx(tuple(true_c), abs=1e-4)
    assert s6.radius == pytest.approx(true_r, abs=1e-4)
    for bad_3d in (
        [(0.0, 0.0, math.nan), (1.0, 0.0, 0.0)],
        [(1.0, 2.0, 3.0), (1.0, 2.0, 3.0)],
        [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        [(1.0, 2.0, 3.0)] * 4,
        [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0), (10.0, 10.0, 0.0)],
        [(0.0, 0.0, 0.0), (2e-5, 0.0, 0.0), (0.0, 2e-5, 0.0), (0.0, 0.0, 2e-5)],
    ):
        with pytest.raises(PropModelError):
            bfit.fit_ball_3d(bad_3d)

    cks3 = [(150.0, 100.0), (100.0, 150.0), (50.0, 100.0)]
    assert bfit.fit_ball_2d_circle(cks3) == pytest.approx((100.0, 100.0, 50.0), abs=1e-4)
    cks5 = [(100.0 + 40.0 * math.cos(a), 80.0 + 40.0 * math.sin(a)) for a in np.linspace(0, 4.5, 5)]
    assert bfit.fit_ball_2d_circle(cks5) == pytest.approx((100.0, 80.0, 40.0), abs=1e-4)
    for bad_2d in (
        [(0.0, 0.0), (10.0, 0.0)],
        [(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)],
        [(0.0, 0.0), (0.4, 0.0), (0.0, 0.4)],
    ):
        with pytest.raises(PropModelError):
            bfit.fit_ball_2d_circle(bad_2d)

    s_uncal = bfit.ball_from_camera_circle(cks5, None)
    assert s_uncal.centre == pytest.approx((100.0, 80.0, 0.0), abs=1e-4)
    cam = _make_cam("camA", tz=360.0, fx=360.0, cx=100.0, cy=80.0)
    s_cal = bfit.ball_from_camera_circle(cks5, cam, nominal_radius=40.0)
    assert s_cal.centre == pytest.approx((0.0, 0.0, 0.0), abs=1e-3)
    with pytest.raises(PropModelError):
        bfit.ball_from_camera_circle(cks5, cam, nominal_radius=-5.0)


def _render_ortho_ball_frames(
    cx: float, cy: float, r_px: float, omega: np.ndarray, times: list[float]
) -> list[tuple[int, float, np.ndarray]]:
    h, w = 160, 160
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    dx, dy = xx - cx, yy - cy
    hit = (dx * dx + dy * dy) < (r_px * r_px)
    dz = -np.sqrt(np.maximum(0.0, r_px * r_px - dx * dx - dy * dy))
    normals = np.column_stack([dx[hit], dy[hit], dz[hit]]) / r_px
    rng = np.random.default_rng(19)
    freqs = rng.uniform(4.0, 10.0, size=(24, 3))
    phases = rng.uniform(0.0, math.tau, size=24)
    wn = float(np.linalg.norm(omega))
    axis = (float(omega[0] / wn), float(omega[1] / wn), float(omega[2] / wn))
    out: list[tuple[int, float, np.ndarray]] = []
    for k, ts in enumerate(times):
        qg = pp.UnitQuaternion.about_axis(axis, wn * ts)
        tex = np.sum(np.sin((normals @ _qrot(qg)) @ freqs.T + phases[None, :]), axis=1)
        im = np.full((h, w), 30.0, dtype=np.float64)
        im[hit] = 128.0 + 90.0 * np.tanh(0.45 * tex)
        out.append((k, ts, im))
    return out


def test_1cam_uncalibrated_fictrac_gap_masking_and_csv_not_hijacked(tmp_path: Path) -> None:
    ball_1c = pp.BallProp("OrthoBall", pp.BallSurface((80.0, 80.0, 0.0), 46.0))
    omega_gt = np.array([0.25, -0.40, 0.30], dtype=np.float64)
    times = [*(k / 30.0 for k in range(8)), *(10.0 + k / 30.0 for k in range(5))]
    frames = _render_ortho_ball_frames(80.0, 80.0, 46.0, omega_gt, times)

    res = opk.track_optical_ball(frames, ball_1c, None)
    assert np.all(np.isnan(res.omega_rad_s[8])) and res.quality[8] == 0.0
    np.testing.assert_allclose(np.mean(res.omega_rad_s[2:7], axis=0), omega_gt, atol=0.09)

    assert np.allclose(opk.track_optical_ball(frames[:1], ball_1c, None).omega_rad_s[0], 0.0)
    gap0 = [
        frames[0],
        (1, 20.0, frames[1][2]),
        (2, 20.033, frames[2][2]),
        (3, 20.066, frames[3][2]),
        (4, 20.100, frames[4][2]),
    ]
    assert np.all(np.isnan(opk.track_optical_ball(gap0, ball_1c, None).omega_rad_s[0]))
    with pytest.raises(PropModelError):
        opk.track_optical_ball(
            frames[:2], pp.BallProp("Off", pp.BallSurface((-90.0, 0.0, 0.0), 5.0)), None
        )

    csv_p = tmp_path / "fictrac_ball.csv"
    out_l: list[object] = []
    w = OpticalPropWorker(
        OpticalBallTask(ball_1c, None, "cam1", frames=frames[:6], output_csv=csv_p)
    )
    w.finished.connect(out_l.append)
    w.run()
    assert len(out_l) == 1 and csv_p.is_file()
    hdr = csv_p.read_text(encoding="utf-8").splitlines()[0]
    assert hdr == "time,quat_w,quat_qx,quat_qy,quat_qz,omega_deg_s,quality"
    assert AOLEksLoader.can_open(csv_p) == 0.0 and CSVLoader.can_open(csv_p) >= 0.8


def test_optical_belt_gap_masking_distortion_guards_and_quality_csv(tmp_path: Path) -> None:
    belt = _rbelt(
        "B3", br.BeltRollers((0.0, 0.0, 0.0), (120.0, 0.0, 0.0), 15.0, 40.0, (0.0, 0.0, 1.0))
    )
    with pytest.raises(PropModelError, match="behind"):
        opk._belt_rectification_grid(belt, _make_cam("cb", tz=-50.0))
    with pytest.raises(PropModelError, match="distortion"):
        opk._belt_rectification_grid(
            belt, _make_cam("cf", tx=-500.0, tz=80.0, dist=(-3.0, 0.0, 0.0, 0.0, 0.0))
        )

    sv = br.BeltSideView("sc", 0, ((20.0, 80.0), (140.0, 80.0), (20.0, 65.0), (140.0, 65.0)))
    b_sv = _rbelt("BSV", br.side_rollers(120.0, 15.0, 40.0), side_view=sv)
    yy, xx = np.mgrid[0:120, 0:180].astype(np.float64)
    ts = [0.0, 0.04, 0.08, 15.0, 15.04, 15.08]
    frs = [
        (k, t, 128.0 + 50.0 * np.sin(0.15 * (xx - 60.0 * k)) + 0.0 * yy) for k, t in enumerate(ts)
    ]
    csv_b = tmp_path / "opt_belt.csv"
    w = OpticalPropWorker(OpticalBeltTask(b_sv, "sc", None, frames=frs, output_csv=csv_b))
    res_l: list[object] = []
    w.finished.connect(res_l.append)
    w.run()
    assert len(res_l) == 1 and "quality" in csv_b.read_text(encoding="utf-8").splitlines()[0]
    assert opk.track_optical_belt(frs, b_sv, "sc", None, max_proposals=4).quality[3] == 0.0


def test_physical_pose_vfr_reimport_and_morphometry_units(tmp_path: Path) -> None:
    cal = rc.fit_scale_2pt(
        "c0",
        (
            rc.CalibrationAnchor("a0", "O", (0.0, 0.0), (0.0, 0.0, 0.0)),
            rc.CalibrationAnchor("a1", "X", (100.0, 0.0), (10.0, 0.0, 0.0)),
        ),
        units="cm",
    )
    vfr_t = np.array([0.0, 0.25, 0.90, 1.15], dtype=np.float64)
    raw = {
        "snout": np.array([[10.0, 0.0], [20.0, 0.0], [50.0, 0.0], [60.0, 0.0]]),
        "tail_base": np.array([[0.0, 0.0], [10.0, 0.0], [40.0, 0.0], [50.0, 0.0]]),
    }
    res = paf.evaluate_physical_mapped_pose(np.arange(4), vfr_t, raw, calibration=cal)
    nested_csv = tmp_path / "trial_physical_3d.csv"
    ppe.write_physical_mapped_pose_csv(nested_csv, res)
    from avialsync.engine.optical_prop_worker import _write_csv

    assert _write_csv(tmp_path / "pose-3d" / "auto_mkdir.csv", vfr_t, {"c": vfr_t}) is not None
    cfg = AOLEksLoader.prepare_import_config(nested_csv, {"fps": 30.0, "fps_provisional": True})
    assert "fps_provisional" not in cfg
    loader = AOLEksLoader()
    loader.open(nested_csv, {"fps": 30.0})
    assert loader.is_frame_indexed() is False
    np.testing.assert_allclose(
        np.concatenate([c[0] for c in loader.read_chunks("snout_x")]), vfr_t, atol=1e-8
    )

    bare_csv = tmp_path / "renamed_pose_table.csv"
    bare_csv.write_text(nested_csv.read_text(encoding="utf-8"), encoding="utf-8")
    assert not companion_path(bare_csv).exists()
    assert AOLEksLoader.can_open(bare_csv) == pytest.approx(0.95)
    loader2 = AOLEksLoader()
    loader2.open(bare_csv, {"fps": 30.0})
    u_map = {c.name: c.unit for c in loader2.channels()}
    assert "body_form_area" in u_map and "animal_speed" in u_map and "animal_accel" in u_map
    np.testing.assert_allclose(
        np.concatenate([c[0] for c in loader2.read_chunks("body_length")]), vfr_t, atol=1e-8
    )


def test_derived_catalog_utc_fnum_and_token_disambiguation(tmp_path: Path) -> None:
    for col_n, exp_u in (
        ("in_zone_arm_1", ""),
        ("dwell_zone_arm_1_s", "s"),
        ("entries_zone_arm_1", ""),
        ("paw_slip", ""),
        ("obj_bearing_deg", "deg"),
        ("snout_dist_to_obj", ""),
        ("stance_width_paw", ""),
        ("com_speed", ""),
        ("vel_norm", ""),
        ("speed_2d", ""),
        ("body_area", ""),
        ("spine_length", ""),
    ):
        assert pfc.is_derived_prop_channel(col_n) == exp_u
        _ = pfc.resolve_derived_channel_unit(col_n, exp_u, "cm", {})

    cal = rc.fit_scale_2pt(
        "c0",
        (
            rc.CalibrationAnchor("a0", "O", (0.0, 0.0), (0.0, 0.0, 0.0)),
            rc.CalibrationAnchor("a1", "X", (100.0, 0.0), (10.0, 0.0, 0.0)),
        ),
        units="cm",
    )
    cdir = tmp_path / "utc_pyr"
    cdir.mkdir()
    utc_t = 1_700_000_000.0 + np.arange(4, dtype=np.float64) * 0.05
    refs: dict[str, ReaderReference] = {}
    for ch in ("paw-1_x", "paw-1_y", "paw_1_x", "paw_1_y"):
        PyramidBuilder(cdir, ch).build_and_save(utc_t, np.arange(4, dtype=np.float64) * 10.0)
        refs[ch] = ReaderReference(cdir, ch, source_id="s", time_map=TimeMap())
    src_f = tmp_path / "s.csv"
    src_f.write_text("stub\n", encoding="utf-8")
    job = PhysicalMappedPoseJob(
        target=tmp_path / "out_physical_3d.csv",
        source=src_f,
        axes={
            "paw-1": (refs["paw-1_x"], refs["paw-1_y"]),
            "paw_1": (refs["paw_1_x"], refs["paw_1_y"]),
        },
        calibration=cal,
    )
    np.testing.assert_array_equal(evaluate_physical_pose_job(job).frame_indices, [0, 1, 2, 3])
    got: list[list[str]] = []
    dw = DerivedPhysicalPoseWorker("s", tmp_path / "d_out", job)
    dw.finished.connect(lambda _s, _d, chs, _u: got.append(chs))
    dw.run()
    assert "paw_1_x" in got[0] and "paw_1_2_x" in got[0]


def _stereo_click(
    c1: CameraModel, c2: CameraModel, fr: int, xyz: tuple[float, float, float]
) -> pp.LadderPoint:
    p1, p2 = c1.project(np.asarray(xyz))[0], c2.project(np.asarray(xyz))[0]
    return pp.LadderPoint(
        (
            pp.StepClick("c1", fr, float(p1[0]), float(p1[1])),
            pp.StepClick("c2", fr, float(p2[0]), float(p2[1])),
        )
    )


def _rbelt(
    name: str,
    rollers: br.BeltRollers,
    *,
    direction: pp.Point3 | None = (1.0, 0.0, 0.0),
    ref_frame: int | None = None,
    vfs: tuple[pp.BeltVisualFrame, ...] = (),
    binding: pp.BeltBinding | None = None,
    corners: tuple[pp.LadderPoint, pp.LadderPoint, pp.LadderPoint, pp.LadderPoint] | None = None,
    side_view: br.BeltSideView | None = None,
) -> pp.BeltProp:
    trk = pp.BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True)
    return pp.BeltProp(
        name,
        trk,
        "mm",
        direction,
        binding=binding,
        visual_reference_frame=ref_frame,
        visual_frames=vfs,
        surface_width=rollers.width,
        surface_normal=rollers.top_normal,
        rollers=rollers,
        corners=corners,
        side_view=side_view,
    )


def test_clockwise_belt_corners_and_unwrapped_visual_travel() -> None:
    cw = ((0.0, 0.0, 40.0), (120.0, 0.0, 40.0), (120.0, 30.0, 40.0), (0.0, 30.0, 40.0))
    ccw = (cw[0], cw[3], cw[2], cw[1])
    r_cw, sp_cw, _ = br.rollers_from_corners(cw, 10.0, None, (60.0, 15.0, 300.0))
    r_cd, _, _ = br.rollers_from_corners(cw, 10.0, 120.0, (60.0, 15.0, 300.0))
    r_ccw, _, _ = br.rollers_from_corners(ccw, 10.0, None, (60.0, 15.0, 300.0))
    assert sp_cw == pytest.approx(120.0) and r_cw.width == pytest.approx(30.0)
    assert r_cd.run_length == pytest.approx(120.0) and r_ccw.width == pytest.approx(30.0)

    c1 = _make_cam("c1", tx=-80.0, tz=420.0, ry=0.15)
    c2 = _make_cam("c2", tx=80.0, tz=420.0, ry=-0.15)
    cams = {"c1": c1, "c2": c2}
    vfs = (
        pp.BeltVisualFrame(0, _stereo_click(c1, c2, 0, r_cw.point_at(285.0))),
        pp.BeltVisualFrame(2, _stereo_click(c1, c2, 2, r_cw.point_at(10.0))),
        pp.BeltVisualFrame(4, _stereo_click(c1, c2, 4, (50.0, 27.0, 40.0))),
        pp.BeltVisualFrame(6, _stereo_click(c1, c2, 6, (50.0, 15.0, 49.5))),
    )
    belt_v = _rbelt("VisLoop", r_cw, ref_frame=2, vfs=vfs)
    assert vpt.belt_visual_state(belt_v, 4, cams) is not None
    assert vpt.belt_visual_problem(belt_v, 6, cams) == vpt.OFF_PATH
    ev = pte.evaluate_prop_3d(
        belt_v, np.arange(5), np.arange(5) * 0.1, cameras=cams, selected_features=("surface_mark",)
    )
    assert ev.derived["visloop_travel"][0] < 0.0 < ev.derived["visloop_travel"][4]
    assert np.all(np.isfinite(ev.features_xyz["surface_mark"]))

    belt_lap = _rbelt(
        "LapLoop", r_cw, ref_frame=2, vfs=(pp.BeltVisualFrame(0, vfs[0].point, lap=-1), vfs[1])
    )
    ev_lap = pte.evaluate_prop_3d(
        belt_lap, np.array([0, 1, 2]), np.array([0.0, 0.1, 0.2]), cameras=cams
    )
    assert ev_lap.derived["laploop_travel"][0] < 0.0


def test_1cam_projection_guards() -> None:
    c1 = _make_cam("c1", tx=-80.0, tz=420.0, ry=0.15)
    c2 = _make_cam("c2", tx=80.0, tz=420.0, ry=-0.15)
    sv = br.BeltSideView("c1", 0, ((20.0, 90.0), (140.0, 90.0), (20.0, 75.0), (140.0, 75.0)))
    b_1c = _rbelt("Side1C", br.side_rollers(120.0, 15.0, 30.0), side_view=sv)
    ev_sv = pte.evaluate_prop_3d(b_1c, np.array([0, 1]), np.array([0.0, 0.1]))
    assert pte.project_prop_to_camera(b_1c, c2, ev_sv, camera_name="c2") == {}
    assert len(pte.project_prop_to_camera(b_1c, c1, ev_sv, camera_name="c1")) > 0

    ar_1c = ArenaProp(
        "Ar1C",
        "beam",
        clicks=(pp.StepClick("c1", 0, 20.0, 50.0), pp.StepClick("c1", 0, 180.0, 50.0)),
        camera="c1",
    )
    ev_ar = pte.evaluate_prop_3d(ar_1c, np.array([0, 1]), np.array([0.0, 0.1]))
    assert all(np.all(np.isnan(a)) for a in pte.project_prop_to_camera(ar_1c, c2, ev_ar).values())
    assert pte.project_prop_to_camera(ar_1c, None, ev_ar) == {}

    ar_deg = ArenaProp(
        "ArDeg",
        "beam",
        clicks=(pp.StepClick("c1", 0, 50.0, 50.0), pp.StepClick("c1", 0, 50.0, 50.0)),
        camera="c1",
    )
    ev_deg = pte.evaluate_prop_3d(ar_deg, np.array([0]), np.array([0.0]))
    px_deg = pte.project_prop_to_camera(ar_deg, None, ev_deg, camera_name="c1")
    assert np.all(np.isnan(px_deg["zone_deck"]))


def test_visual_ball_single_landmark_interpolation() -> None:
    c1 = _make_cam("c1", tx=-80.0, tz=420.0, ry=0.15)
    c2 = _make_cam("c2", tx=80.0, tz=420.0, ry=-0.15)
    m0 = ((30.0, 0.0, 0.0), (0.0, 30.0, 0.0), (0.0, 0.0, 30.0))
    q1 = pp.UnitQuaternion.about_axis((0.0, 0.0, 1.0), 0.4)
    m2 = tuple(q1.rotate(p) for p in m0)
    b_vis = pp.BallProp(
        "VB",
        pp.BallSurface((0.0, 0.0, 0.0), 30.0),
        visual_reference_frame=0,
        visual_frames=(
            pp.BallVisualFrame(0, tuple(_stereo_click(c1, c2, 0, p) for p in m0)),
            pp.BallVisualFrame(2, tuple(_stereo_click(c1, c2, 2, p) for p in m2)),
        ),
    )
    ev_bv = pte.evaluate_prop_3d(
        b_vis,
        np.array([0, 1, 2]),
        np.array([0.0, 0.05, 0.1]),
        cameras={"c1": c1, "c2": c2},
        selected_features=("landmark_0",),
    )
    assert list(ev_bv.features_xyz) == ["landmark_0"]
    assert np.all(np.isfinite(ev_bv.features_xyz["landmark_0"][1]))


def test_belt_and_ladder_calibration_reresolve() -> None:
    c1 = _make_cam("c1", tx=-80.0, tz=480.0, ry=0.15)
    c2 = _make_cam("c2", tx=80.0, tz=480.0, ry=-0.15)
    cams = {"c1": c1, "c2": c2}
    cams_c = {
        "c1": _make_cam("c1", tx=-80.0, tz=390.0, ry=0.15),
        "c2": _make_cam("c2", tx=80.0, tz=390.0, ry=-0.15),
    }
    pts = ((0.0, 0.0, 0.0), (140.0, 0.0, 0.0), (140.0, 50.0, 0.0), (0.0, 50.0, 0.0))
    rc_pts = tuple(_stereo_click(c1, c2, 0, p) for p in pts)
    raw4 = (rc_pts[0], rc_pts[1], rc_pts[2], rc_pts[3])
    res4 = (
        raw4[0].resolved(cams),
        raw4[1].resolved(cams),
        raw4[2].resolved(cams),
        raw4[3].resolved(cams),
    )
    r0, _, _ = br.rollers_from_corners(pts, 12.0, None, (0.0, 0.0, 450.0))
    bc = _rbelt(
        "CB",
        r0,
        direction=(-1.0, 0.0, 0.0),
        binding=pp.BeltBinding("s.csv", "c", 0, 0.0, r0.length, 1.0),
        corners=res4,
    )
    bre = pp.resolve_with_calibration(bc, cams_c)
    assert isinstance(bre, pp.BeltProp) and bre.rollers is not None and bre.binding is not None
    assert bre.binding.reference_distance == pytest.approx(bre.rollers.length)

    rcd, _, _ = br.rollers_from_corners(pts, 12.0, 120.0, (0.0, 0.0, 450.0))
    braw = _rbelt("RB", rcd, direction=None, corners=raw4)
    assert isinstance(pp.resolve_with_calibration(braw, cams_c), pp.BeltProp)
    assert isinstance(
        pp.resolve_with_calibration(dataclasses.replace(braw, corners=res4), cams_c), pp.BeltProp
    )
    bdeg = dataclasses.replace(bc, corners=(raw4[0], raw4[0], raw4[0], raw4[0]))
    assert isinstance(pp.resolve_with_calibration(bdeg, cams_c), pp.BeltProp)
    buns = pp.resolve_with_calibration(bc, {"c1": c1})
    assert (
        isinstance(buns, pp.BeltProp) and buns.corners is not None and buns.corners[0].xyz is None
    )
    lre = pfile.resolve_with_calibration(
        pp.Ladder("LC", (pp.LadderStep("s1", "S1", (res4[0],)),)), cams_c
    )
    assert isinstance(lre, pp.Ladder) and lre.steps[0].points[0].xyz != res4[0].xyz
    assert (
        pfile.resolve_with_calibration(
            pp.BallProp("B", pp.BallSurface((0, 0, 0), 20.0)), cams_c
        ).name
        == "B"
    )
