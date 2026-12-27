"""Release-gate 100% core coverage for arenas, optical, operant, interactions, and Phase 4."""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path

import numpy as np
import pytest

import avialsync.core.optical_prop_kinematics as opk
import avialsync.core.physical_animal_form as paf
import avialsync.core.physical_pose_export as ppe
import avialsync.core.physical_props as pp
import avialsync.core.prop_animal_interactions as pai
import avialsync.core.roi_calibration as rc
import avialsync.core.visual_operant_detectors as vod
import avialsync.core.wheel as wm
from avialsync.core import belt_rollers
from avialsync.core.arena_props import ArenaProp, triangulate_arena_clicks
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import CalibrationError, PropModelError
from avialsync.core.rois import CircleROI, PolygonROI, RectROI, WellGridROI

_ck = pp.StepClick
_lp = pp.LadderPoint
_anc = rc.CalibrationAnchor


def _cam(
    name: str = "cam1",
    pos: tuple[float, float, float] = (0.0, 0.0, 500.0),
    dist: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0, 0.0),
    size: tuple[int, int] = (120, 100),
) -> CameraModel:
    rot = np.array([math.pi, 0.0, 0.0])
    rmat = CameraModel("tmp", size, np.eye(3), rotation=rot).rotation_matrix()
    f = 500.0 if size[0] == 640 else 200.0
    kmat = np.array([[f, 0.0, 0.5 * size[0]], [0.0, f, 0.5 * size[1]], [0.0, 0.0, 1.0]])
    return CameraModel(name, size, kmat, np.asarray(dist, float), rot, -rmat @ np.asarray(pos))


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


def _wheel(name: str = "w1", cx: float = 0.0) -> wm.Wheel:
    g = wm.WheelGeometry((cx, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), 40.0, 10.0, 6)
    f = wm.WheelFit(
        g, (0, 1), (wm.ClickResidual(0, wm.LEFT, "c1", 0.5),), (), (), 40.0, False, False
    )
    return wm.Wheel(wm.WheelSpec(name, 6, 40.0, "mm"), 0, (), f)


def test_arena_props_geometry_and_triangulation_edges() -> None:
    assert (
        ArenaProp("dc", "circular_arena", points_3d=((0.0, 0.0, 0.0),) * 3).plane_to_3d(10.0, 0.0)
        is not None
    )
    bx = ArenaProp(
        "bx",
        "open_field_box",
        params=(("length", 300.0),),
        points_3d=((0, 0, 0), (100, 0, 0), (200, 0, 0)),
    )
    assert bx._dims()[1] == pytest.approx(300.0)
    a2 = ArenaProp("a2", "plus_maze", clicks=(_ck("c1", 0, 10.0, 10.0),), camera="c1")
    assert (
        a2.plane_to_3d(0, 0) is None
        and a2.world_to_plane(np.zeros((2, 3))) is None
        and a2.wireframe_3d() == ()
    )
    assert (
        a2.pixels_to_plane(np.array([[10.0, 10.0]])) is None
        and a2.plane_to_pixel(0, 0, "c2") is None
    )
    assert (
        a2.plane_to_pixel(0, 0, "c1") is None
        and a2.dynamic_point_uvw(math.nan) is None
        and a2.dynamic_point_uvw(1.0) is None
    )
    assert (
        ArenaProp(
            "az", "beam", clicks=(_ck("c1", 0, 10, 10), _ck("c1", 0, 10, 10)), camera="c1"
        )._two_click_basis("c1")
        is None
    )
    assert (
        ArenaProp(
            "as",
            "plus_maze",
            clicks=tuple(_ck("c1", 0, float(k), float(k)) for k in range(4)),
            camera="c1",
        ).plane_view_for("c1")
        is None
    )
    assert (
        ArenaProp(
            "am",
            "beam",
            clicks=(_ck("c1", 0, 1, 2), _ck("c2", 0, 10, 10), _ck("c2", 0, 60, 10)),
            camera="c1",
        ).plane_to_pixel(0, 0, "c2")
        is not None
    )


def test_arena_props_wireframe_and_triangulation_edges() -> None:
    bar = _cam("c1", dist=(-2.5, 0, 0, 0, 0), size=(640, 480))
    cks4 = (
        _ck("c1", 0, 300, 220),
        _ck("c1", 0, 340, 220),
        _ck("c1", 0, 300, 260),
        _ck("c1", 0, 340, 260),
    )
    apv = ArenaProp(
        "apv", "open_field_box", params=(("wall_height", 50.0),), clicks=cks4, camera="c1"
    )
    assert len(apv.wireframe_2d("c1")) >= 1 and len(apv.wireframe_2d("c1", camera_model=bar)) >= 1
    uv = apv.pixels_to_plane(
        np.array([[math.nan, 0.0], [-50.0, -50.0], [320.0, 240.0]]), camera_model=bar
    )
    assert uv is not None and np.isnan(uv[0, 0]) and np.isnan(uv[1, 0]) and np.isfinite(uv[2, 0])
    _ = ArenaProp(
        "ac", "circular_arena", points_3d=((0, 0, 0), (500, 0, 0), (0, 50, 0))
    ).wireframe_2d("c1", _cam("c1", (500, 0, 300), (-2.5, 0, 0, 0, 0), (640, 480)))
    assert (
        ArenaProp(
            "p2", "pendulum", clicks=(_ck("c1", 0, 100, 100), _ck("c1", 0, 100, 200)), camera="c1"
        ).plane_to_pixel(10, 20, "c1")
        is not None
    )
    assert (
        ArenaProp("b3", "beam", points_3d=((0, 0, 0), (50, 0, 0))).plane_to_pixel(
            0, 0, "c1", _cam("c1", (0, 0, -100))
        )
        is None
    )
    assert (
        ArenaProp("f3", "beam", points_3d=((900, 900, 0), (950, 900, 0))).wireframe_2d(
            "c1", _cam("c1", (0, 0, 300), (-2.5, 0, 0, 0, 0), (640, 480))
        )
        == ()
    )

    km = np.array([[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]])
    cp1, cp2 = (
        CameraModel("p1", (640, 480), km),
        CameraModel("p2", (640, 480), km, translation=np.array([-100.0, 0.0, 0.0])),
    )
    assert (
        triangulate_arena_clicks(
            [(_ck("p1", 0, 320, 240),), (_ck("p1", 0, 320, 240), _ck("p2", 0, 320, 240))],
            {"p1": cp1, "p2": cp2},
        )
        == ()
    )
    c1, c2 = _cam("c1", (-100, 0, 400), size=(640, 480)), _cam("c2", (100, 0, 400), size=(640, 480))
    assert (
        triangulate_arena_clicks(
            [(_ck("c1", 0, 320, 5), _ck("c2", 0, 320, 475))], {"c1": c1, "c2": c2}
        )
        == ()
    )


def test_optical_ball_kinematics_edges() -> None:
    assert opk._to_grey_float(np.ones((12, 12, 3))).shape == (12, 12) and opk._to_grey_float(
        np.ones((12, 12, 1))
    ).shape == (12, 12)
    with pytest.raises(PropModelError):
        opk._to_grey_float(np.ones(5))
    assert len(list(opk.iter_timed_greyscale_frames(np.ones((3, 10, 10))))) == 3
    assert len(list(opk.iter_timed_greyscale_frames(np.ones((12, 12, 3))))) == 12
    assert (
        len(list(opk.iter_timed_greyscale_frames([(0.1, np.ones((8, 8))), np.ones((8, 8))]))) == 2
    )
    assert np.allclose(opk._quat_to_rotvec(pp.UnitQuaternion.identity()), 0.0)

    rx = np.array([0.0, math.pi / 2.0, 0.0])
    rm_x = CameraModel("cx", (120, 100), np.eye(3), rotation=rx).rotation_matrix()
    km = np.array([[200.0, 0.0, 60.0], [0.0, 200.0, 50.0], [0.0, 0.0, 1.0]])
    cam_x = CameraModel("cx", (120, 100), km, np.zeros(5), rx, -rm_x @ np.array([200.0, 0.0, 0.0]))
    bx = pp.BallProp("bx", pp.BallSurface((0.0, 0.0, 0.0), 40.0))
    gx = opk._ball_cap_geometry(bx, cam_x, (100, 120))
    assert len(gx[1]) >= 16

    ka = np.array([[60.0, 0.0, 70.0], [0.0, 400.0, 70.0], [0.0, 0.0, 1.0]])
    ca = CameraModel(
        "ca",
        (140, 140),
        ka,
        np.zeros(5),
        np.array([math.pi, 0.0, 0.0]),
        np.array([0.0, 0.0, 200.0]),
    )
    assert (
        len(
            opk._ball_cap_geometry(
                pp.BallProp("ba", pp.BallSurface((0, 0, 0), 30.0)), ca, (140, 140)
            )[1]
        )
        >= 16
    )
    with pytest.raises(PropModelError, match="too small or off-screen"):
        opk._ball_cap_geometry(
            pp.BallProp("tb", pp.BallSurface((5000, 0, 0), 10.0)), _cam(), (100, 120)
        )


def test_optical_ball_solver_and_tracking_edges() -> None:
    rx = np.array([0.0, math.pi / 2.0, 0.0])
    rm_x = CameraModel("cx", (120, 100), np.eye(3), rotation=rx).rotation_matrix()
    km = np.array([[200.0, 0.0, 60.0], [0.0, 200.0, 50.0], [0.0, 0.0, 1.0]])
    cam_x = CameraModel("cx", (120, 100), km, np.zeros(5), rx, -rm_x @ np.array([200.0, 0.0, 0.0]))
    bx = pp.BallProp("bx", pp.BallSurface((0.0, 0.0, 0.0), 40.0))
    gx = opk._ball_cap_geometry(bx, cam_x, (100, 120))
    rng = np.random.default_rng(7)
    t1, t2, blk = (
        rng.normal(128, 30, (100, 120)),
        rng.normal(128, 30, (100, 120)),
        np.ones((100, 120)) * 50.0,
    )
    assert opk._solve_ball_gn((t1, blk), cam_x, gx, np.zeros(3))[1] == 0.0
    _ = opk._solve_ball_gn((t1, 255.0 - t1), cam_x, gx, np.zeros(3))
    yy, xx = np.mgrid[0:100, 0:120].astype(float)
    _ = opk._solve_ball_gn(
        ((xx - 60) ** 2 + (yy - 50) ** 2 + 0.02 * (xx - 60), -(xx - 60)), cam_x, gx, np.zeros(3)
    )
    assert len(opk.track_optical_ball([], bx, cam_x).frame_indices) == 0
    assert len(opk.track_optical_ball([(0, 0.0, t1)], bx, cam_x).frame_indices) == 1
    assert (
        len(
            opk.track_optical_ball(
                [
                    (0, 0.0, t1),
                    (1, 0.05, 0.65 * t1 + 0.75 * t2),
                    (2, 0.1, 0.15 * t1 + 0.98 * t2),
                    (3, 0.15, blk),
                ],
                bx,
                cam_x,
            ).frame_indices
        )
        == 4
    )


def test_optical_belt_and_wheel_edges() -> None:
    k2 = np.array([[200.0, 0.0, 100.0], [0.0, 200.0, 100.0], [0.0, 0.0, 1.0]])
    fc = CameraModel("c1", (200, 200), k2, np.array([0.0, 0.8, 0.45, 0.0, 0.0]))
    sv = belt_rollers.BeltSideView(
        "c1", 0, ((45.89, 65.64), (154.11, 65.64), (42.25, 71.05), (157.75, 71.05))
    )
    with pytest.raises(PropModelError, match="beyond the horizon"):
        opk._belt_rectification_grid(
            _belt("bh", belt_rollers.side_rollers(100.0, 10.0, 20.0), side_view=sv), fc
        )
    b3 = pp.BeltProp("b3", pp.BeltTrack(((0.0, 0.0, 0.0), (80.0, 0.0, 0.0))))
    with pytest.raises(PropModelError, match="calibrated CameraModel"):
        opk._belt_rectification_grid(b3, None)

    assert opk._shift_1d_subpixel(np.ones(16), np.ones(16)) == (0.0, 0.0)
    assert opk._shift_1d_subpixel(np.sin(np.arange(16.0)), np.cos(np.arange(16.0)))[1] == 0.5
    pe, ce = np.zeros(120), np.zeros(120)
    pe[61:63], ce[1:3] = 10.0, 10.0
    assert opk._shift_1d_subpixel(pe, ce)[0] == pytest.approx(40.0)

    c = _cam()
    t1 = (np.zeros(1, int), np.zeros(1), np.ones(1), np.zeros(1, int), 20.0)
    assert (
        opk._belt_proposals(b3, ("c1", c, None), t1, 0) == ()
        and opk._belt_proposals(b3, ("c1", None, None), t1, 2) == ()
    )
    _ = opk._belt_proposals(
        b3, ("c1", c, None), (np.arange(5), np.zeros(5), np.ones(5), np.zeros(5, int), 20.0), 2
    )
    assert (
        opk._belt_proposals(
            b3,
            ("c1", c, None),
            (np.array([0, 1]), np.array([0.0, 500.0]), np.ones(2), np.zeros(2, int), -50.0),
            4,
        )
        == ()
    )
    assert len(opk.track_optical_belt([], b3, "c1", c).frame_indices) == 0

    wo = _wheel("wo", cx=5000.0)
    with pytest.raises(PropModelError, match="Too few camera-facing"):
        opk._wheel_rim_sampling(wo, c, (100, 120))
    assert opk._wheel_proposals(
        wo.geometry, ("c1", c), (np.zeros(1, int), np.zeros(1), np.zeros(1), np.ones(1) * 5), 0
    ) == ((), ())
    _ = opk._wheel_proposals(
        _wheel("w0").geometry,
        ("c1", c),
        (np.arange(5), np.zeros(5), np.zeros(5), np.array([0.5, 5, 5, 5, 5.0])),
        2,
    )
    assert len(opk.track_optical_wheel([], wo, "c1", c).frame_indices) == 0


def test_visual_operant_detectors_edges() -> None:
    m = np.zeros((10, 10), dtype=bool)
    m[3:7, 3:7] = True
    assert (
        len(vod._iter_raw_frames(np.ones((3, 10, 10)))) == 3
        and len(vod._iter_raw_frames(np.ones((10, 10, 3)))) == 10
    )
    assert len(vod._iter_raw_frames([(0.1, np.ones((10, 10))), np.ones((10, 10))])) == 2
    with pytest.raises(PropModelError):
        vod._validate_mask(np.zeros((10, 10), dtype=bool))
    assert vod._channel_plane(np.ones((6, 6, 1)), "beam_occlusion").shape == (6, 6)
    assert (
        vod._otsu_1d(np.ones(8) * 3.0) == 3.0
        and len(vod._rising_edges(np.empty(0), np.empty(0))) == 0
    )
    assert list(vod._rising_edges(np.array([0.0, 1.0, 2.0]), np.array([1.0, 0.0, 1.0]))) == [
        0.0,
        2.0,
    ]

    with pytest.raises(PropModelError, match="Unsupported operant"):
        vod.detect_roi_led_or_beam([], m, mode="invalid")
    assert len(vod.detect_roi_led_or_beam([], m).times_s) == 0
    bg, flat = (
        np.zeros((10, 10), bool),
        [(0, 0.0, np.ones((10, 10)) * 5.0), (1, 0.1, np.ones((10, 10)) * 5.0)],
    )
    bg[0:2, 0:2] = True
    for bg_arg, mk in ((bg, m), (np.zeros((4, 4), bool), m), (None, np.ones((10, 10), bool))):
        assert len(vod.detect_roi_led_or_beam(flat, mk, bg_mask=bg_arg).event_times_s) == 0

    assert (
        len(vod._extract_template_vec(np.ones((10, 10, 3)), m)) == 16
        and len(vod._extract_template_vec(np.arange(16.0), m)) == 16
    )
    with pytest.raises(PropModelError, match="template shape"):
        vod._extract_template_vec(np.ones(3), m)
    with pytest.raises(PropModelError, match="must differ"):
        vod.detect_articulated_state(flat, m, np.ones((10, 10)), np.ones((10, 10)))
    assert (
        len(vod.detect_articulated_state([], m, np.ones((10, 10)), np.zeros((10, 10))).times_s) == 0
    )
    assert np.allclose(
        vod.detect_articulated_state(flat, m, np.ones((10, 10)) * 10, np.zeros((10, 10))).signal,
        0.5,
    )
    tp = np.zeros((10, 10))
    tp[3:5, 3:7] = 20.0
    assert len(vod.detect_articulated_state(flat, m, tp, 20.0 - tp).signal) == 2

    with pytest.raises(PropModelError, match="frequency band"):
        vod.detect_lickspout_bouts(flat, m, band_hz=(8.0, 4.0))
    assert len(vod.detect_lickspout_bouts([], m).times_s) == 0 and np.all(
        vod.detect_lickspout_bouts(flat, m).state_ttl == 0.0
    )
    fp = [(k, k * 0.2, np.full((10, 10), 200.0 if k in (2, 27) else 0.0)) for k in range(30)]
    assert np.any(vod.detect_lickspout_bouts(fp, m, band_hz=(6.0, 10.0)).state_ttl > 0.0)


def test_prop_animal_interactions_edges() -> None:
    w, ts = _wheel("w1"), np.array([0.0, 0.1, 0.2])
    assert len(pai._sample_prop_locus_3d(w)[0]) == 30
    rol = belt_rollers.BeltRollers((0.0, 0.0, 0.0), (100.0, 0.0, 0.0), 15.0, 30.0, (0.0, 0.0, 1.0))
    assert len(pai._sample_prop_locus_3d(_belt("br", rol))[0]) == 34
    assert (
        len(
            pai._sample_prop_locus_3d(
                pp.BeltProp("bc", pp.BeltTrack(((0, 0, 0), (50, 0, 0), (25, 30, 0)), True))
            )[0]
        )
        == 27
    )
    assert (
        len(pai._sample_prop_locus_3d(pp.BeltProp("bo", pp.BeltTrack(((0, 0, 0), (50, 0, 0)))))[0])
        == 9
    )

    cks = (_ck("c1", 0, 10, 10), _ck("c2", 0, 12, 10))
    s1, s2 = (
        pp.LadderStep("s1", "S1", (_lp(cks, (0, 0, 0), 0.1),), irregular="shifted"),
        pp.LadderStep("s2", "S2", (_lp(cks, (90, 0, 0), 0.1),)),
    )
    assert (
        len(
            pai._sample_prop_locus_3d(
                pp.Ladder("l1", (s1, s2), pattern=pp.RungPattern("s1", "s2", 4, True))
            )[0]
        )
        >= 4
    )
    r1 = pp.LadderStep("r1", "R1", (_lp(cks, (0, 0, 0), 0.1), _lp(cks, (0, 20, 0), 0.1)))
    r2 = pp.LadderStep("r2", "R2", (_lp(cks, (90, 0, 0), 0.1), _lp(cks, (90, 20, 0), 0.1)))
    assert (
        len(
            pai._sample_prop_locus_3d(
                pp.Ladder("l2", (r1, r2), pattern=pp.RungPattern("r1", "r2", 4))
            )[0]
        )
        > 14
    )

    obj = ArenaProp("obj", "zone_object", params=(("radius", 25.0),))
    assert len(pai._sample_prop_locus_3d(obj)[0]) == 0 and pai._sample_arena_locus_2d(obj)[
        1
    ] == pytest.approx(25.0)
    assert np.all(np.isnan(pai._nearest_locus(np.zeros((2, 3)), np.empty((0, 3)), 10.0)[0]))
    assert np.all(np.isnan(pai._nearest_locus(np.full((2, 3), np.nan), np.zeros((1, 3)), 10.0)[0]))
    assert len(pai.compute_prop_animal_interactions(w, ts, {}).channels) == 0
    assert len(pai.compute_prop_animal_interactions(w, ts, {"bad": np.zeros(2)}).channels) == 0


def test_prop_animal_interactions_slips_and_zones_edges() -> None:
    w, ts = _wheel("w1"), np.array([0.0, 0.1, 0.2])
    cks = (_ck("c1", 0, 10, 10), _ck("c2", 0, 12, 10))
    s1 = pp.LadderStep("s1", "S1", (_lp(cks, (0, 0, 0), 0.1),), irregular="shifted")
    s2 = pp.LadderStep("s2", "S2", (_lp(cks, (90, 0, 0), 0.1),))
    lad2, paw = (
        pp.Ladder("lto", (s1, s2)),
        np.array([[10.0, 0.0, 2.0], [10.0, 0.0, math.nan], [10.0, 0.0, -20.0]]),
    )
    bps = {"paw_l": paw, "head": np.zeros((3, 3)), "neck": np.zeros((3, 3)), "f2": np.zeros((3, 2))}
    assert (
        "paw_l_slip"
        in pai.compute_prop_animal_interactions(lad2, ts, bps, head_pair=("neck", "head")).channels
    )
    lad1 = pp.Ladder("lone", (s1, pp.LadderStep("su", "SU", (_lp((_ck("c1", 0, 5, 5),)),))))
    _ = pai.compute_prop_animal_interactions(lad1, ts, {"paw_l": paw})
    assert (
        pai._detect_foot_slips(lad2, ts, {"paw_2d": np.zeros((3, 2))}, 5.0, {}, {}) == []
        and pai._slip_plane_for(w, 5.0)[0] is None
    )
    _ = pai.compute_prop_animal_interactions(
        ArenaProp("bm", "beam", points_3d=((0, 0, 0), (200, 0, 0), (0, 30, 0))), ts, {"paw_l": paw}
    )
    _ = pai.compute_prop_animal_interactions(
        lad1, np.array([0.0]), {"nose": np.array([[10.0, 20.0]])}
    )
    ac2 = ArenaProp(
        "ac2",
        "open_field_box",
        clicks=(
            _ck("c1", 0, 0, 0),
            _ck("c1", 0, 100, 0),
            _ck("c1", 0, 0, 100),
            _ck("c1", 0, 100, 100),
        ),
        camera="c1",
    )
    for pt in ([[math.nan, math.nan]], [[50.0, 50.0]]):
        _ = pai.compute_prop_animal_interactions(ac2, np.array([0.0]), {"body": np.array(pt)})
    _ = pai.compute_prop_animal_interactions(
        ArenaProp("au", "open_field_box"),
        np.array([0.0]),
        {"body": np.array([[math.nan, math.nan]])},
    )


def test_roi_calibration_edges() -> None:
    with pytest.raises(CalibrationError):
        _anc("a1", "A1", (math.nan, 0.0), (0.0, 0.0, 0.0))
    a0, a1 = (
        _anc("a1", "A1", (0.0, 0.0), (0.0, 0.0, 0.0)),
        _anc("a2", "A2", (100.0, 0.0), (50.0, 0.0, 0.0)),
    )
    cal2, cam = rc.fit_scale_2pt("c1", (a0, a1)), _cam("c1", (50.0, 50.0, 300.0))
    assert (cal2 == "x") is False
    for fn, arg in (
        (rc.PhysicalROICalibration, ("c1", "bad", "mm", (a0, a1), 0.0, 0.0)),
        (rc.fit_scale_2pt, ("c1", (a0,))),
        (rc.fit_planar_homography, ("c1", (a0, a1))),
    ):
        with pytest.raises(CalibrationError):
            fn(*arg)  # type: ignore[operator]

    nc = [
        _anc(f"a{i}", f"A{i}", p, w)
        for i, (p, w) in enumerate(
            [
                ((0, 0), (0, 0, 0)),
                ((100, 0), (100, 0, 0)),
                ((100, 100), (100, 100, 20)),
                ((0, 100), (0, 100, 0)),
            ]
        )
    ]
    with pytest.raises(CalibrationError, match="coplanar Z"):
        rc.fit_planar_homography("c1", nc)
    bw = [
        _anc("1", "1", (10, 10), (0, 0, 0)),
        _anc("2", "2", (140, 110), (100, 0, 0)),
        _anc("3", "3", (110, 15), (100, 100, 0)),
        _anc("4", "4", (15, 95), (0, 100, 0)),
    ]
    with pytest.raises(CalibrationError, match="horizon"):
        rc.fit_planar_homography("c1", bw)

    assert np.all(np.isnan(rc._ray_plane(cam, np.full((2, 2), np.nan), 0.0))) and np.all(
        np.isnan(rc._ray_plane(cam, np.array([[60.0, 50.0]]), 600.0))
    )
    with pytest.raises(CalibrationError):
        rc.fit_camera_from_roi_3d("c1", (0, 100), (a0,) * 6)
    sw = [(0, 0, 200), (80, 0, 200), (0, 80, 200), (80, 80, 220), (40, 40, 250), (30, 20, -200)]
    sa = [
        _anc(
            f"s{i}",
            f"S{i}",
            (60.0 + 150.0 * x / z, 50.0 + 150.0 * y / z),
            (float(x), float(y), float(z)),
        )
        for i, (x, y, z) in enumerate(sw)
    ]
    with pytest.raises(CalibrationError, match="positive-depth"):
        rc.fit_camera_from_roi_3d("c1", (120, 100), sa)


def test_roi_calibration_3d_and_mapping_edges() -> None:
    a0 = _anc("a1", "A1", (0.0, 0.0), (0.0, 0.0, 0.0))
    a1 = _anc("a2", "A2", (100.0, 0.0), (50.0, 0.0, 0.0))
    cal2, cam = rc.fit_scale_2pt("c1", (a0, a1)), _cam("c1", (50.0, 50.0, 300.0))
    for bad_c in ((cal2,), (cal2, cal2)):
        with pytest.raises(CalibrationError):
            rc.build_multi_camera_roi_calibration(bad_c)
    for bad_a in (np.zeros((3, 2)), np.full((3, 3), np.nan)):
        with pytest.raises(CalibrationError):
            rc.fit_arena_3d_alignment("3d", bad_a, np.zeros_like(bad_a))
    s3 = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]])
    c3 = rc.fit_arena_3d_alignment("3d", s3, s3)
    with pytest.raises(CalibrationError, match="cannot map 2D"):
        rc.map_pixels_to_physical(c3, np.array([[10.0, 20.0]]))
    with pytest.raises(CalibrationError, match="cannot project 2D"):
        rc.map_physical_to_pixels(c3, np.array([[10.0, 20.0, 0.0]]))
    with pytest.raises(CalibrationError, match="no 3D rigid"):
        rc.map_3d_to_arena(cal2, s3)
    assert np.all(np.isnan(rc.map_3d_to_arena(c3, np.full((2, 3), np.nan))))
    assert np.all(np.isnan(rc.map_pixels_to_physical(cal2, np.full((2, 2), np.nan)))) and np.all(
        np.isnan(rc.map_physical_to_pixels(cal2, np.full((2, 3), np.nan)))
    )
    cc = dataclasses.replace(
        cal2, mode="box_3d_pnp", homography_3x3=None, scale_origin_axis=None, fitted_camera=cam
    )
    assert np.all(np.isnan(rc.map_physical_to_pixels(cc, np.array([[50.0, 50.0, 900.0]]))))
    chp = rc.PhysicalROICalibration(
        "c1",
        "homography_planar",
        "mm",
        (a0, a1),
        0.0,
        0.0,
        homography_3x3=((1, 0, 0), (0, 1, 0), (0.01, 0, 1)),
    )
    assert np.all(np.isnan(rc.map_physical_to_pixels(chp, np.array([[200.0, 0.0, 0.0]]))))
    chg = rc.PhysicalROICalibration(
        "c1",
        "homography_planar",
        "mm",
        (a0, a1),
        0.0,
        0.0,
        homography_3x3=((1e15, 0, 0), (0, 1e15, 0), (0, 0, 1)),
    )
    assert rc._resolve_3d_cam(chg, cam, True)[0] is None


def test_physical_animal_form_2d_edges() -> None:
    assert paf.infer_body_form_spec(()) == paf.PhysicalBodyFormSpec()
    assert paf.infer_body_form_spec(("m",)).spine_chain == ("m",)
    fr, ts, cam = np.array([0, 1]), np.array([0.0, 0.1]), _cam("c1", (50.0, 50.0, 300.0))
    r0 = paf.evaluate_physical_mapped_pose(np.array([0]), np.array([0.0]), {})
    assert r0.form_wireframe_3d(-1) == () and r0.form_wireframe_3d(0) == ()

    spec = paf.PhysicalBodyFormSpec(
        ("snout",), ("left_ear", "right_ear"), None, (("left_paw", "right_paw"), ("ml", "mr"))
    )
    n2 = [math.nan, math.nan]
    raw = {
        "snout": np.array([[60.0, 40.0]]),
        "left_ear": np.array([[55.0, 50.0], n2]),
        "right_ear": np.array([[65.0, 50.0], n2]),
        "left_paw": np.array([[52.0, 55.0], n2]),
        "right_paw": np.array([[68.0, 55.0], n2]),
    }
    cks = tuple(_ck("c1", 0, x, y) for x, y in ((10, 10), (110, 10), (10, 90), (110, 90)))
    a2 = ArenaProp("b2", "open_field_box", clicks=cks, camera="c1", units="mm")
    rois = (
        CircleROI("cr", "C", 60, 50, 20, role="zone"),
        PolygonROI("pr", "P", ((20, 20), (80, 20), (80, 80)), role="arena"),
        PolygonROI("bp", "B", ((0, 0), (1, 1)), role="zone"),
        WellGridROI("wg", "W", 1, 2, ((20, 20), (80, 20), (80, 50), (20, 50)), role="operant"),
        RectROI("ex", "I", 0, 0, 10, 10, role="exclusion"),
    )
    lad = pp.Ladder("l", (pp.LadderStep("s", "S", (_lp((_ck("c1", 0, 5, 5),)),)),))
    res = paf.evaluate_physical_mapped_pose(
        fr, ts, raw, arena=a2, rois=rois, props=(a2, lad), form_spec=spec
    )
    assert np.isfinite(res.form_channels["body_width"][0])
    assert len(res.form_wireframe_2d(0, camera_model=cam)) >= 1
    assert res.form_wireframe_2d(0, camera_model=_cam("c1", (50, 50, -300))) == ()
    assert len(res.form_wireframe_2d(0)) >= 1 and res.form_wireframe_3d(1) == ()
    nan_tr = {"nose": np.full((2, 2), np.nan), "tail": np.full((2, 2), np.nan)}
    _ = paf.evaluate_physical_mapped_pose(fr, ts, nan_tr, arena=a2)
    res_px = paf.evaluate_physical_mapped_pose(
        fr, ts, {"dot": np.array([[25.0, 30.0], [25.0, 30.0]])}, rois=(rois[0],)
    )
    assert len(res_px.form_wireframe_3d(0)) == 1


def test_physical_animal_form_3d_edges() -> None:
    fr, ts, cam = np.array([0, 1]), np.array([0.0, 0.1]), _cam("c1", (50.0, 50.0, 300.0))
    a2 = ArenaProp(
        "b2",
        "open_field_box",
        clicks=(
            _ck("c1", 0, 10, 10),
            _ck("c1", 0, 110, 10),
            _ck("c1", 0, 10, 90),
            _ck("c1", 0, 110, 90),
        ),
        camera="c1",
        units="mm",
    )
    s3 = np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0], [0.0, 100.0, 0.0], [0.0, 0.0, 50.0]])
    c3, bm = (
        rc.fit_arena_3d_alignment("3d", s3, s3),
        ArenaProp("bm", "beam", points_3d=((0, 0, 0), (100, 0, 0), (0, 20, 0)), units="mm"),
    )
    tr3 = {
        "nose": np.array([[10.0, 5.0, 0.0], [20.0, 5.0, 0.0]]),
        "tail": np.array([[0.0, 5.0, 0.0], [10.0, 5.0, 0.0]]),
    }
    for kw in ({"calibration": c3, "arena": bm, "props": (bm,)}, {"arena": bm}, {}):
        _ = paf.evaluate_physical_mapped_pose(fr, ts, tr3, **kw)  # type: ignore[arg-type]

    a4 = [
        _anc("1", "1", (10, 10), (0, 0, 0)),
        _anc("2", "2", (110, 10), (100, 0, 0)),
        _anc("3", "3", (110, 90), (100, 80, 0)),
        _anc("4", "4", (10, 90), (0, 80, 0)),
    ]
    ch, dot = rc.fit_planar_homography("c1", a4), {"dot": np.array([[50.0, 50.0], [60.0, 50.0]])}
    _ = paf.evaluate_physical_mapped_pose(fr, ts, dot, calibration=ch)
    _ = paf.evaluate_physical_mapped_pose(fr, ts, dot, calibration=ch, arena=a2)
    _ = paf.evaluate_physical_mapped_pose(
        fr,
        ts,
        dot,
        calibration=ch,
        arena=ArenaProp("a1", "open_field_box", clicks=(_ck("c1", 0, 10, 10),), camera="c1"),
    )
    assert (
        paf._collect_zones(
            rc.PhysicalROICalibration(
                "c1", "box_3d_pnp", "mm", (a4[0], a4[1]), 0.0, 0.0, fitted_camera=cam
            ),
            None,
            (),
            None,
        )[1]
        == []
    )


def test_physical_pose_csv_export_edges(tmp_path: Path) -> None:
    a4 = [
        _anc("1", "1", (10, 10), (0, 0, 0)),
        _anc("2", "2", (110, 10), (100, 0, 0)),
        _anc("3", "3", (110, 90), (100, 80, 0)),
        _anc("4", "4", (10, 90), (0, 80, 0)),
    ]
    rh = paf.evaluate_physical_mapped_pose(
        np.array([0, 1]),
        np.array([0.0, 0.1]),
        {"dot": np.array([[50.0, 50.0], [60.0, 50.0]])},
        calibration=rc.fit_planar_homography("c1", a4),
    )
    p_csv = tmp_path / "tracks_physical_3d.csv"
    assert ppe.is_physical_mapped_pose_csv(p_csv) is True
    for txt, exp in (
        ("{bad", True),
        ("[1]", True),
        (json.dumps({"kind": "edited-pose"}), False),
        (json.dumps({"n": 1}), True),
    ):
        companion_path(p_csv).write_text(txt, encoding="utf-8")
        assert ppe.is_physical_mapped_pose_csv(p_csv) is exp
    rc_res = dataclasses.replace(
        rh,
        mapped_points={"dot": rh.mapped_points["dot"], "ns": rh.mapped_points["dot"]},
        form_channels={**rh.form_channels, "dot_speed": np.ones(2)},
    )
    assert "dot_speed_2" in ppe.write_physical_mapped_pose_csv(
        tmp_path / "c_physical_3d.csv", rc_res, include_zones=False
    ).read_text(encoding="utf-8")
    assert (
        ppe.write_physical_mapped_pose_csv(
            tmp_path / "m_physical_3d.csv",
            rh,
            include_speeds=False,
            include_form=False,
            include_zones=False,
        )
        .read_text(encoding="utf-8")
        .startswith("fnum,dot_x,dot_y,dot_z,time_s")
    )
