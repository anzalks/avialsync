"""Release-gate 100% core coverage for props, wheels, calibration, readers, and eval."""

from __future__ import annotations

import dataclasses
import math
import tomllib
from pathlib import Path

import numpy as np
import pytest

import avialsync.core.physical_props as pp
import avialsync.core.prop_feature_catalog as pfc
import avialsync.core.prop_tracking_eval as pte
import avialsync.core.prop_tracking_export as ptx
import avialsync.core.prop_tracking_kinematics as ptk
import avialsync.core.rotary_calibration as rcal
import avialsync.core.visual_prop_tracking as vpt
import avialsync.core.wheel as wm
from avialsync.core import (
    arena_prop_io,
    belt_rollers,
    calibration,
    ladder_support,
    plane_view,
    prop_file,
    wheel_fit,
    wheel_fit_labelled,
)
from avialsync.core.arena_props import ArenaProp, ArenaZone
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.calibration import CameraModel, epipolar_curve
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.errors import PropModelError, RotaryCalibrationError, WheelFitError
from avialsync.core.prop_context import PropContext
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.rotary_motion import PeriodicRotaryMotion
from avialsync.core.timeline import TimeMap

_ck = pp.StepClick
_lp = pp.LadderPoint


def _cam(
    name: str = "cam1",
    pos: tuple[float, float, float] = (0.0, 0.0, 500.0),
    dist: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0, 0.0),
    flip_z: bool = False,
) -> CameraModel:
    rot = np.array([math.pi, 0.0, 0.0]) if not flip_z else np.zeros(3)
    rmat = CameraModel("tmp", (640, 480), np.eye(3), rotation=rot).rotation_matrix()
    kmat = np.array([[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]])
    return CameraModel(
        name, (640, 480), kmat, np.asarray(dist, float), rot, -rmat @ np.asarray(pos)
    )


def _belt(name: str, rol: belt_rollers.BeltRollers, **kw: object) -> pp.BeltProp:
    pts = tuple(rol.point_at(s) for s in rol.sample_distances(8))
    return pp.BeltProp(
        name,
        pp.BeltTrack(pts, True),
        rollers=rol,
        surface_width=rol.width,
        surface_normal=rol.top_normal,
        travel_direction=(1.0, 0.0, 0.0),
        **kw,  # type: ignore[arg-type]
    )


def _wheel(name: str = "w1", rad: float = 50.0) -> wm.Wheel:
    g = wm.WheelGeometry((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), rad, 10.0, 6)
    f = wm.WheelFit(
        g, (0, 1), (wm.ClickResidual(0, wm.LEFT, "c1", 0.5),), (), (), rad, False, False
    )
    return wm.Wheel(wm.WheelSpec(name, 6, rad, "mm"), 0, (), f)


def test_prop_file_export_and_visual_belt_endcap(tmp_path: Path) -> None:
    assert prop_file.write_arena(
        tmp_path, ArenaProp("box1", "open_field_box", units="mm")
    ).is_file()
    csv_p = tmp_path / "custom_track_export.csv"
    csv_p.write_text("fnum,time_s\n0,0.0\n", encoding="utf-8")
    companion_path(csv_p).write_text("{corrupt", encoding="utf-8")
    assert ptx.is_prop_tracking_3d_csv(csv_p) is False

    c1, c2 = _cam("c1", (-120.0, -200.0, 400.0)), _cam("c2", (220.0, 200.0, 400.0))
    rol = belt_rollers.BeltRollers((0.0, 0.0, 0.0), (200.0, 0.0, 0.0), 20.0, 40.0, (0.0, 0.0, 1.0))
    p1, p2 = (c.project(np.array([rol.point_at(215.0)]))[0] for c in (c1, c2))
    cks = (_ck("c1", 5, float(p1[0]), float(p1[1])), _ck("c2", 5, float(p2[0]), float(p2[1])))
    b = _belt(
        "belt1", rol, visual_frames=(pp.BeltVisualFrame(5, _lp(cks)),), visual_reference_frame=5
    )
    assert vpt.belt_visual_state(b, 5, {"c1": c1, "c2": c2}) is not None
    assert vpt.belt_visual_problem(b, 5, {"c1": c1, "c2": c2}) is None


def test_wheel_and_labelled_fit_edges() -> None:
    with pytest.raises(PropModelError):
        wm.WheelSpec("w1", bar_count=8, radius=math.nan)
    z3, u_z, u_x = (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
    for bad in (
        (z3, u_z, u_x, 50.0, 10.0, 0),
        ((0.0, 0.0), u_z, u_x, 50.0, 10.0, 8),
        (z3, u_z, u_x, math.nan, 10.0, 8),
        (z3, z3, u_x, 50.0, 10.0, 8),
    ):
        with pytest.raises(PropModelError):
            wm.WheelGeometry(*bad)  # type: ignore[arg-type]

    spec = wm.WheelSpec("w1", bar_count=12, radius=100.0)
    cks = [
        wm.EndClick(b, s, (("c1", float(b), 1.0), ("c2", float(b), 2.0)))
        for b in (0, 2, 5)
        for s in (wm.LEFT, wm.RIGHT)
    ]
    g = wm.WheelGeometry(z3, u_z, u_x, 100.0, 20.0, 12)
    meds = iter([1.0, 3.0, 4.0, 5.0])

    def _fit(*_a: object, **_k: object) -> wm.WheelFit:
        return wm.WheelFit(
            g,
            (0, 2),
            (wm.ClickResidual(0, wm.LEFT, "c1", next(meds, 5.0)),),
            (),
            (),
            100.0,
            False,
            False,
        )

    assert (
        wheel_fit_labelled.fit_labelled(
            spec, cks, {}, flipped=False, fitter=_fit, quality=lambda *_: "noisy"
        ).fit.median_px
        == 1.0
    )

    def _fail(*_a: object, **_k: object) -> wm.WheelFit:
        raise WheelFitError("bad")

    with pytest.raises(WheelFitError, match="bad"):
        wheel_fit_labelled.fit_labelled(
            spec, cks[:4], {}, flipped=False, fitter=_fail, quality=lambda *_: None
        )


def test_belt_rollers_and_plane_view_edges() -> None:
    p_ok = ((0.0, 0.0, 0.0), (0.0, 20.0, 0.0), (100.0, 0.0, 0.0), (100.0, 20.0, 0.0))
    with pytest.raises(PropModelError, match="viewpoint"):
        belt_rollers.rollers_from_corners(p_ok, 10.0, None, (math.nan, 0.0, 10.0))
    p_zr = ((0.0, -10.0, 0.0), (0.0, 10.0, 0.0), (-10.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    with pytest.raises(PropModelError, match="apart along the belt"):
        belt_rollers.rollers_from_corners(p_zr, 10.0, None, (0.0, 0.0, 50.0))
    p_zw = ((0.0, 0.0, 0.0), (0.0, 5e-7, 0.0), (0.01, 0.0, 0.0), (0.01, 5e-7, 0.0))
    with pytest.raises(PropModelError, match="nonzero belt width"):
        belt_rollers.rollers_from_corners(p_zw, 10.0, None, (0.0, 0.0, 50.0))
    with pytest.raises(PropModelError, match="roller dimensions"):
        belt_rollers.BeltSideView("c1", 0, ((10, 10), (110, 10), (10, 30), (110, 30))).plane_view()

    sq = ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))
    bad_i = ((300.0, 100.0), (340.0, 100.0), (340.0, 150.0), (300.0, 150.0))
    with pytest.raises(PropModelError, match="valid lens area"):
        plane_view.PlaneView(sq, bad_i, _cam("c1", dist=(0.0, 0.0, 10.0, 0.0, 0.0)))

    good_i = ((300.0, 220.0), (340.0, 220.0), (340.0, 260.0), (300.0, 260.0))
    pv = plane_view.PlaneView(sq, good_i, camera=_cam("c1", dist=(-2.5, 0.0, 0.0, 0.0, 0.0)))
    assert pv.pixel(500.0, 500.0) is None and pv.plane(-50.0, -50.0) is None
    nc = CameraModel(
        "nan", (640, 480), np.array([[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]])
    )
    pv_n = plane_view.PlaneView(sq, good_i, camera=nc)
    nc.matrix[0, 2] = math.nan
    assert pv_n.pixel(5.0, 5.0) is None


def test_rotary_calibration_edges() -> None:
    with pytest.raises(RotaryCalibrationError, match="span enough encoder"):
        rcal._check_design_conditioning(1e-13 * np.eye(3), has_harmonics=True)
    bad_m = object.__new__(PeriodicRotaryMotion)
    object.__setattr__(bad_m, "gain", 0.0)
    object.__setattr__(bad_m, "harmonics", ())
    assert rcal._is_monotonic_model(bad_m) is False

    des, obs_w = np.array([[0.0], [10.0], [20.0], [30.0]]), np.array([0.0, 10.0, 20.0, 47.9])
    assert (
        rcal._solve_rotary_seed(
            np.array([1.0]), 1.0, des, obs_w, 36.0, np.array([0.5]), np.array([1.5]), 0.2
        )
        is not None
    )
    obs = [
        rcal.RotaryObservation(float(r), float((r + 90.0 * math.sin(math.radians(r))) % 360.0))
        for r in range(0, 360, 45)
    ]
    with pytest.raises(RotaryCalibrationError, match="non-monotonic"):
        rcal.fit_periodic_rotary(
            obs, 0.0, 360.0, initial_gain=1.0, harmonic_orders=(1,), gain_tolerance=0.01
        )


def test_wheel_fit_calibration_and_channel_reader_edges(tmp_path: Path) -> None:
    c1, c2 = _cam("c1", (-150.0, 0.0, 400.0)), _cam("c2", (150.0, 0.0, 400.0))
    assert wheel_fit._views_have_depth([(c1, (math.nan, 0.0)), (c2, (320.0, 240.0))]) is False
    g_neg = wheel_fit._geometry_from(
        np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -50.0, -12.0]), None, 8
    )
    assert g_neg.radius == pytest.approx(50.0) and g_neg.half_width == pytest.approx(12.0)

    cks = [
        wm.EndClick(0, wm.LEFT, (("c1", 300.0, 240.0),)),
        wm.EndClick(0, wm.RIGHT, (("c1", 340.0, 240.0),)),
    ]
    prob = wheel_fit._problem(cks, {"c1": c1}, {0: 0}, math.pi / 4.0)
    r_mix = wheel_fit._residuals(
        np.array([0.0, 0.0, 0.0, -150.0, 0.0, 400.0, 0.0, 50.0]), prob, 10.0
    )
    r_beh = wheel_fit._residuals(
        np.array([0.0, 0.0, 0.0, -150.0, 0.0, 600.0, 0.0, 5.0]), prob, 10.0
    )
    assert np.all(np.isfinite(r_mix)) and np.all(r_beh > 1e3)

    assert calibration._radial_fold_limit(0.0, 0.0, 0.0) == float("inf")
    assert bool(
        _cam("t", dist=(0.0, 0.0, 0.01, -0.01, 0.0)).valid_distortion_mask(np.array([[0.1, 0.1]]))[
            0
        ]
    )
    assert len(epipolar_curve(c1, c2, (320.0, 240.0), samples=16)) > 0
    assert (
        len(
            epipolar_curve(
                c1, _cam("aw", (0.0, 0.0, 900.0), flip_z=True), (320.0, 240.0), samples=8
            )
        )
        == 0
    )

    PyramidBuilder(tmp_path, "ch").build_and_save(np.arange(10.0) * 0.1, np.arange(10.0))
    pr = PyramidReader(tmp_path, "ch")
    try:
        tm = TimeMap()
        tm.set_exact_mapping(np.array([2.0, 2.9]), np.array([0.0, 0.9]))
        mr = MappedChannelReader(pr, tm)
        assert mr.available_sample_at(0.5) is None and len(mr.raw_slice(10.0, 11.0)[0]) == 0
        assert (
            len(mr.raw_slice(2.0, 2.5)[0]) > 0 and list(mr.iter_raw_chunks(100, 10.0, 11.0)) == []
        )
        assert len(mr.query(2.0, 2.5, 16)[0]) > 0
        mr.set_mapping(-2.0, 0.0)
        assert mr.sample_count() == 10 and mr.neighbour_sample_time(2.2, 1) == pytest.approx(2.3)
        assert mr.available_sample_at(-5.0) is None and len(mr.mapped_columns()[0]) == 10
    finally:
        pr.close()


def test_catalog_and_ladder_support_edges() -> None:
    assert pfc.disambiguated_derived_prefix("wheel", ()) == "wheel"
    assert pfc.disambiguated_derived_prefix("other", ["wheel"]) == "other"
    b3 = pp.BeltProp("b3", pp.BeltTrack(((0.0, 0.0, 0.0), (50.0, 0.0, 0.0))))
    sv = belt_rollers.BeltSideView("c1", 0, ((0.0, 0.0), (50.0, 0.0), (0.0, 10.0), (50.0, 10.0)))
    b2 = _belt("b2", belt_rollers.side_rollers(50.0, 10.0, 20.0), side_view=sv)
    assert pfc.prop_has_3d_geometry(b3) and not pfc.prop_has_3d_geometry(b2)
    pend = ArenaProp("p1", "pendulum", points_3d=((0.0, 0.0, 100.0), (0.0, 0.0, 0.0)), units="mm")
    assert any(f.feature_id == "bob" for f in pfc.prop_features_for(pend))

    ca, cb = (
        (_ck("c1", 0, 10.0, 20.0), _ck("c2", 0, 12.0, 20.0)),
        (_ck("c1", 0, 90.0, 20.0), _ck("c2", 0, 92.0, 20.0)),
    )
    s1 = pp.LadderStep("s1", "S1", (_lp(ca, (0.0, 0.0, 0.0), 0.1),))
    s2 = pp.LadderStep("s2", "S2", (_lp(cb, (80.0, 0.0, 0.0), 0.1),))
    lad1 = pp.Ladder(
        "lad1", (s1, s2), pattern=pp.RungPattern("s1", "s2", 3, between_endpoints=True)
    )
    assert any(
        sp.feature_id.startswith("est_step_") for sp, _ in pfc.ladder_2d_feature_pixels(lad1, "c1")
    )

    lad_m = pp.Ladder("ladm", (s1, s2))
    object.__setattr__(lad_m, "pattern", pp.RungPattern("missing_a", "missing_b", 3))
    assert ladder_support.lay_out_rungs(lad_m, camera="c1").generated == ()
    lat = ladder_support._Lattice(
        (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0), (3.0, 0.0, 0.0)
    )
    assert lat.spacing((4.0, 0.0, 0.0)) == pytest.approx(2.0)

    c_ok, c_bar = (
        _cam("c1", (0.0, 0.0, 300.0)),
        _cam("c1", (0.0, 0.0, 300.0), dist=(-2.5, 0.0, 0.0, 0.0, 0.0)),
    )
    r1 = pp.LadderStep(
        "r1", "R1", (_lp((_ck("c1", 0, 300.0, 230.0),)), _lp((_ck("c1", 0, 340.0, 230.0),)))
    )
    r2 = pp.LadderStep(
        "r2", "R2", (_lp((_ck("c1", 0, 300.0, 260.0),)), _lp((_ck("c1", 0, 340.0, 260.0),)))
    )
    _ = pfc.ladder_2d_feature_pixels(
        pp.Ladder("lf", (r1, r2), pattern=pp.RungPattern("r1", "r2", 8)), "c1", camera_model=c_bar
    )
    assert ladder_support._point_in_camera(_lp(ca, (10.0, 5.0, 0.0), 0.1), "c1", c_ok) is not None
    assert ladder_support._point_in_camera(_lp(ca, (0.0, 0.0, 500.0), 0.1), "c1", c_ok) is None
    assert ladder_support._point_in_camera(_lp(ca, (900.0, 900.0, 0.0), 0.1), "c1", c_bar) is None


def test_physical_props_and_prop_store_edges() -> None:
    cks = (_ck("c1", 0, 10.0, 20.0), _ck("c2", 0, 12.0, 20.0))
    s1 = pp.LadderStep("s1", "S1", (_lp(cks, (0.0, 0.0, 0.0), 0.1),))
    s2 = pp.LadderStep("s2", "S2", (_lp(cks, (80.0, 0.0, 0.0), 0.1),))
    lad = pp.Ladder("lad1", (s1, s2), pattern=pp.RungPattern("s1", "s2", 3, between_endpoints=True))
    ck0 = _ck("c1", 0, 10.0, 20.0)
    lp0 = _lp((ck0,))
    assert lp0.with_click(ck0) is lp0 and lad.layout.pattern == lad.pattern
    with pytest.raises(PropModelError, match="true or false"):
        pp.BallBinding("s", ("w", "x", "y", "z"), 0.0, (1.0, 0.0, 0.0, 0.0), invert_quaternion=1)  # type: ignore[arg-type]

    store = pp.PropStore()
    store.clear()
    wv = pp.WheelView(store)
    wv.clear()
    store.set("lad1", lad)
    store.set_step("lad1", "s1", s1, context=PropContext(cameras=()))
    wv.load((_wheel("w1"),))
    assert store.names() == {"lad1", "w1"}
    wv.clear()
    assert store.names() == {"lad1"}
    store.clear()
    assert store.names() == set()


def test_tracking_kinematics_and_eval_edges() -> None:
    rf, ts = np.array([0, 2, 4], dtype=np.int64), np.array([0.0, 0.2, 0.4], dtype=np.float64)
    assert len(ptk._visual_span_alpha(rf, ts, 10, 20, np.array([True, True]))[0]) == 0
    assert (
        len(
            ptk._visual_span_alpha(np.array([0, 4]), np.array([0.0, 0.4]), 0, 4, np.array([True]))[
                0
            ]
        )
        == 0
    )
    assert ptk._visual_span_alpha(rf, None, 0, 4, None)[1][0] == pytest.approx(0.5)
    assert len(ptk._visual_span_alpha(rf, np.array([0.0, 0.2, math.nan]), 0, 2, None)[0]) == 0
    assert ptk._visual_span_alpha(rf, np.array([1.0, 1.0, 1.0]), 0, 4, None)[1][0] == pytest.approx(
        0.5
    )
    s_anti = ptk._slerp_unit_pair((1.0, 0.0, 0.0, 0.0), (-1.0, 0.0, 0.0, 0.0), np.array([0.5]))
    assert np.allclose(np.linalg.norm(s_anti, axis=1), 1.0)

    c1, c2 = _cam("c1", (-120.0, -150.0, 400.0)), _cam("c2", (120.0, 150.0, 400.0))
    cams = {"c1": c1, "c2": c2}
    rol = belt_rollers.BeltRollers((0.0, 0.0, 0.0), (100.0, 0.0, 0.0), 15.0, 30.0, (0.0, 0.0, 1.0))

    def _pair(fr: int, pt: tuple[float, float, float]) -> pp.LadderPoint:
        q1, q2 = c1.project(np.array([pt]))[0], c2.project(np.array([pt]))[0]
        return _lp(
            (_ck("c1", fr, float(q1[0]), float(q1[1])), _ck("c2", fr, float(q2[0]), float(q2[1])))
        )

    bvfs = tuple(
        pp.BeltVisualFrame(fr, _pair(fr, rol.point_at(s)), lap=0)
        for fr, s in ((1, 10.0), (2, 20.0))
    )
    _ = pte.evaluate_prop_3d(
        _belt("bv", rol, visual_frames=bvfs, visual_reference_frame=1),
        np.array([10, 11]),
        np.array([0.0, 0.1]),
        cameras=cams,
    )

    mp = ((30.0, 0.0, 0.0), (0.0, 30.0, 0.0), (0.0, 0.0, 30.0))
    ball_vfs = tuple(
        pp.BallVisualFrame(fr, (_pair(fr, mp[0]), _pair(fr, mp[1]), _pair(fr, mp[2])))
        for fr in (1, 2)
    )
    ball = pp.BallProp(
        "ballv",
        pp.BallSurface((0.0, 0.0, 0.0), 30.0),
        visual_frames=ball_vfs,
        visual_reference_frame=1,
    )
    _ = pte.evaluate_prop_3d(ball, np.array([10, 11]), np.array([0.0, 0.1]), cameras=cams)


def test_prop_eval_and_arena_io_edges() -> None:
    cams = {"c1": _cam("c1", (-120.0, -150.0, 400.0)), "c2": _cam("c2", (120.0, 150.0, 400.0))}
    p3 = ArenaProp("pend3", "pendulum", points_3d=((0.0, 0.0, 120.0), (0.0, 0.0, 20.0)), units="mm")
    ev3 = pte.evaluate_prop_3d(p3, np.array([0, 1]), np.array([0.0, math.nan]), cameras=cams)
    assert "bob" in ev3.features_xyz

    p2 = ArenaProp(
        "p2",
        "pendulum",
        clicks=(_ck("c1", 0, 320, 100), _ck("c1", 0, 320, 220)),
        camera="c1",
        units="mm",
    )
    ev2 = pte.evaluate_prop_3d(p2, np.array([0, 1]), np.array([0.0, math.nan]))
    ev2x = dataclasses.replace(
        ev2, features_xyz={**ev2.features_xyz, "extra": np.full((2, 3), np.nan)}
    )
    assert np.isfinite(pte.project_prop_to_camera(p2, None, ev2x, camera_name="c1")["bob"][0, 0])

    ev_f = dataclasses.replace(
        ev3, features_xyz={"far": np.array([[950.0, 950.0, 0.0], [950.0, 950.0, 0.0]])}
    )
    assert np.all(
        np.isnan(
            pte._project_3d_features(p3, _cam("c1", (0, 0, 300), dist=(-3, 0, 0, 0, 0)), ev_f)[
                "far"
            ]
        )
    )

    ev1 = pte.PropEvaluated3D(
        np.array([0]), np.array([0.0]), {"un": np.full((1, 3), np.nan)}, {}, {}
    )
    assert (
        pte.project_prop_to_camera(
            pp.Ladder("le", (pp.LadderStep("s1", "S1", (_lp((_ck("c2", 0, 1, 2),)),)),)),
            None,
            ev1,
            camera_name="c1",
        )
        == {}
    )
    assert np.all(
        np.isnan(
            pte.project_prop_to_camera(
                pp.Ladder("lc", (pp.LadderStep("s1", "S1", (_lp((_ck("c1", 0, 5, 6),)),)),)),
                None,
                ev1,
                camera_name="c1",
            )["un"]
        )
    )


def test_arena_prop_io_validation_edges() -> None:
    for fn, bad in (
        (arena_prop_io._mapping, "n"),
        (arena_prop_io._records, "n"),
        (arena_prop_io._text, 1),
        (arena_prop_io._integer, True),
        (arena_prop_io._number, True),
        (arena_prop_io._number, math.inf),
        (arena_prop_io._point3, [1.0, 2.0]),
    ):
        with pytest.raises(PropModelError):
            fn(bad)  # type: ignore[operator]
    with pytest.raises(PropModelError, match="Unsupported arena shape"):
        arena_prop_io.parse_arena_document(
            {"name": "a"},
            tomllib.loads('format = 3\nname = "a"\nkind = "arena"\n[arena]\nshape = "bogus"\n'),
        )
    with pytest.raises(PropModelError):
        ArenaZone("z", "Z", ((0.0, 0.0), (1.0, 0.0), (math.nan, 1.0)))
    with pytest.raises(PropModelError):
        ArenaProp("a", "open_field_box", points_3d=((0.0, 0.0, math.nan), (1.0, 0.0, 0.0)))
