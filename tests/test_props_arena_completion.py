"""Ground-truth unit tests for 14 ArenaProp shapes, holes, interactions, and re-resolution."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path

import numpy as np
import pytest

import avialsync.core.arena_prop_io as apio
import avialsync.core.belt_rollers as br
import avialsync.core.ladder_support as ls
import avialsync.core.physical_animal_form as paf
import avialsync.core.physical_props as pp
import avialsync.core.prop_animal_interactions as pai
import avialsync.core.prop_eval_helpers as peh
import avialsync.core.prop_feature_catalog as pfc
import avialsync.core.prop_file as pfile
import avialsync.core.prop_kinematics_helpers as pkh
import avialsync.core.prop_tracking_eval as pte
import avialsync.core.roi_calibration as rc
import avialsync.core.wheel as wm
from avialsync.core.arena_props import (
    ARENA_SHAPES,
    ArenaProp,
    ArenaZone,
    arena_expected_clicks,
    triangulate_arena_clicks,
)
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import PropModelError


def _cam(
    name: str = "camA",
    *,
    tx: float = 0.0,
    tz: float = 550.0,
    ry: float = 0.0,
    dist: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0),
) -> CameraModel:
    return CameraModel(
        name=name,
        size=(480, 480),
        matrix=np.array([[400.0, 0.0, 240.0], [0.0, 400.0, 240.0], [0.0, 0.0, 1.0]]),
        distortions=np.asarray(dist, dtype=np.float64),
        rotation=np.array([0.0, ry, 0.0], dtype=np.float64),
        translation=np.array([tx, 0.0, tz], dtype=np.float64),
    )


def _ck(x: float, y: float, cam: str = "camA") -> pp.StepClick:
    return pp.StepClick(cam, 0, x, y)


def _lp(x: float, y: float, cam: str = "camA") -> pp.LadderPoint:
    return pp.LadderPoint((_ck(x, y, cam),))


def _sp(c1: CameraModel, c2: CameraModel, x: float, y: float, z: float) -> pp.LadderPoint:
    p1, p2 = c1.project(np.array([x, y, z]))[0], c2.project(np.array([x, y, z]))[0]
    pt = pp.LadderPoint((_ck(float(p1[0]), float(p1[1])), _ck(float(p2[0]), float(p2[1]), "camB")))
    return pt.resolved({"camA": c1, "camB": c2})


def _wheel(name: str = "RunWheel", world_r: float = 100.0, spec_r: float = 10.0) -> wm.Wheel:
    g = wm.WheelGeometry((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), world_r, 15.0, 8)
    f = wm.WheelFit(g, (0, 1), (wm.ClickResidual(0, wm.LEFT, "camA", 0.4),), (), (), world_r)
    return wm.Wheel(wm.WheelSpec(name, 8, spec_r, "cm"), 0, (), f)


def _side_belt(name: str, cam: str = "camA") -> pp.BeltProp:
    rs = br.side_rollers(100.0, 15.0, 25.0)
    trk = pp.BeltTrack(tuple(rs.point_at(s) for s in rs.sample_distances()), True)
    sv = br.BeltSideView(cam, 0, ((120.0, 150.0), (220.0, 150.0), (120.0, 135.0), (220.0, 135.0)))
    return pp.BeltProp(
        name,
        trk,
        "mm",
        (1.0, 0.0, 0.0),
        surface_width=rs.width,
        surface_normal=rs.top_normal,
        rollers=rs,
        side_view=sv,
    )


def _scale_cal() -> rc.PhysicalROICalibration:
    a0 = rc.CalibrationAnchor("a0", "O", (100.0, 100.0), (0.0, 0.0, 0.0))
    a1 = rc.CalibrationAnchor("a1", "X", (300.0, 100.0), (20.0, 0.0, 0.0))
    return rc.fit_scale_2pt("camA", (a0, a1), units="cm")


def test_fourteen_arena_shapes_multi_well_operant_lever_and_mazes_3d(tmp_path: Path) -> None:
    assert "multi_well" in ARENA_SHAPES and "operant_lever" in ARENA_SHAPES
    assert arena_expected_clicks("operant_lever") == 2 and arena_expected_clicks("multi_well") == 4
    box_pts = ((0.0, 0.0, 0.0), (120.0, 0.0, 0.0), (120.0, 80.0, 0.0), (0.0, 80.0, 0.0))
    mw = ArenaProp(
        "P6",
        "multi_well",
        points_3d=box_pts,
        params=(("rows", 2.0), ("cols", 3.0), ("wall_height", 12.0)),
    )
    assert len(mw.zones()) == 6 and len(mw.wireframe_3d()) >= 8

    lev = ArenaProp("D1", "operant_lever", clicks=(_ck(100, 100), _ck(160, 100)), camera="camA")
    assert {z.zone_id for z in lev.zones()} == {"closed_zone", "open_zone"}
    assert len(lev.wireframe_2d("camA")) == 3
    pfile.write_prop(tmp_path, lev)
    assert pfile.read_props(tmp_path)[0][0].name == "D1"

    c, s = math.cos(2.0 * math.pi / 3.0), math.sin(2.0 * math.pi / 3.0)
    ym_p = (
        (10.0, 20.0, 0.0),
        (260.0, 20.0, 0.0),
        (10 + 250 * c, 20 + 250 * s, 0.0),
        (10 + 250 * c, 20 - 250 * s, 0.0),
    )
    assert ArenaProp("YM", "y_maze", points_3d=ym_p).plane_to_3d(0, 0) == pytest.approx((10, 20, 0))
    yo = ArenaProp("YO", "y_maze", points_3d=ym_p, params=(("arm_length", 180.0),))
    assert len(yo.zones()) == 4

    ep = ((250.0, 0.0, 0.0), (0.0, 250.0, 0.0), (-250.0, 0.0, 0.0), (0.0, -250.0, 0.0))
    ef = ((250.0, 0.0, 0.0), (0.0, -250.0, 0.0), (-250.0, 0.0, 0.0), (0.0, 250.0, 0.0))
    epm = ArenaProp("EPM", "plus_maze", points_3d=ep)
    assert "open_arm_1" in {z.zone_id for z in epm.zones()}
    assert any(any(pt[2] > 50.0 for pt in seg) for seg, _s in epm.wireframe_3d())
    ef_prop = ArenaProp("EF", "plus_maze", points_3d=ef)
    assert ef_prop.plane_to_3d(0, 0) == pytest.approx((0, 0, 0))
    assert any(any(pt[2] > 50.0 for pt in seg) for seg, _s in ef_prop.wireframe_3d())
    e0 = ArenaProp(
        "E0", "plus_maze", points_3d=(ep[0], ep[3], ep[0], ep[1]), params=(("wall_height", 0.0),)
    )
    assert len(e0.wireframe_3d()) == 5
    assert len(ArenaProp("RC", "radial_arm", params=(("arm_count", 5.0),), units="cm").zones()) == 6
    assert len(ArenaProp("RM", "radial_arm", params=(("arm_count", 6.0),), units="m").zones()) == 7


def test_t_maze_y_maze_circular_1cam_plane_views_and_distortion_guards() -> None:
    tp = ((0.0, 0.0, 0.0), (0.0, -250.0, 0.0), (250.0, 0.0, 0.0), (-250.0, 0.0, 0.0))
    tf = ((0.0, 0.0, 0.0), (0.0, -250.0, 0.0), (-250.0, 0.0, 0.0), (250.0, 0.0, 0.0))
    assert ArenaProp("TM", "t_maze", points_3d=tp).plane_to_3d(250, 0) == pytest.approx((250, 0, 0))
    assert ArenaProp("TF", "t_maze", points_3d=tf).plane_to_3d(250, 0) == pytest.approx(
        (-250, 0, 0)
    )

    cd = _cam("camA", tz=650.0, dist=(-0.12, 0.02, 0.0, 0.0, 0.0))
    tcks = tuple(_ck(*map(float, cd.project(np.asarray(p))[0])) for p in tp)
    tm1 = ArenaProp("TM1", "t_maze", clicks=tcks, camera="camA")
    assert tm1._plane_anchors_2d()[0][0] == (0.0, 0.0)
    for cm in (None, cd):
        px = tm1.plane_to_pixel(120.0, 0.0, "camA", camera_model=cm)
        assert px is not None
        uv = tm1.pixels_to_plane(np.asarray([px]), "camA", camera_model=cm)
        assert uv is not None and uv[0] == pytest.approx([120.0, 0.0], abs=1e-3)

    col = tuple(_ck(float(k * 20), 100.0) for k in range(4))
    assert ArenaProp("TB", "t_maze", clicks=col, camera="camA").plane_view_for("camA") is None
    cf = _cam("camA", dist=(-3.0, 0.0, 0.0, 0.0, 0.0))
    assert pkh.fit_t_maze_affine(250.0, [(5, 5), (5, 10), (10, 5), (0, 5)], cf) is None
    ncks = (_ck(240, 240), _ck(240, 255), _ck(255, 240), _ck(225, 240))
    aff = ArenaProp("TC", "t_maze", clicks=ncks, camera="camA").plane_view_for("camA", cf)
    assert aff is not None and aff.pixel(5000, 5000) is None and aff.plane(5000, 5000) is None

    ycks = (_ck(240, 240), _ck(340, 240), _ck(190, 326), _ck(190, 154))
    ccks = (_ck(340, 240), _ck(240, 340), _ck(140, 240), _ck(240, 140))
    assert ArenaProp("Y1", "y_maze", clicks=ycks, camera="camA").plane_view_for("camA") is not None
    c1_ar = ArenaProp("C1", "circular_arena", clicks=ccks, camera="camA")
    assert c1_ar.plane_view_for("camA") is not None


def test_utc_rotarod_and_pendulum_units_and_kinematics() -> None:
    utc = 1_700_000_000.0 + np.array([0.0, 1.0, 2.0], dtype=np.float64)
    rod = ArenaProp(
        "RodUTC",
        "rotarod",
        clicks=(_ck(100, 200), _ck(300, 200)),
        params=(("rpm_0", 5.0), ("accel_rpm_s", 1.0)),
        camera="camA",
    )
    ev_r = pte.evaluate_prop_3d(rod, np.arange(3), utc)
    np.testing.assert_allclose(ev_r.derived["rodutc_rpm"], [5.0, 6.0, 7.0])
    assert np.all(np.isnan(rod.rotarod_kinematics(np.array([math.nan]))[0]))
    xs = [p[0] for p in rod.wireframe_2d("camA", time_s=float(utc[1]), ref_t0=float(utc[0]))[0][0]]
    assert max(xs) - min(xs) > 2.0

    pcm = ArenaProp("PCM", "pendulum", points_3d=((0.0, 0.0, 0.0), (0.0, 0.0, 25.0)), units="cm")
    pmm = ArenaProp("PMM", "pendulum", points_3d=((0.0, 0.0, 250.0), (0.0, 0.0, 0.0)), units="mm")
    assert pcm.plane_to_3d(0.0, 0.0) == pytest.approx((0.0, 0.0, 25.0))
    ec = pte.evaluate_prop_3d(pcm, np.arange(3), utc)
    em = pte.evaluate_prop_3d(pmm, np.arange(3), utc)
    np.testing.assert_allclose(ec.derived["pcm_angle_deg"], em.derived["pmm_angle_deg"], atol=1e-9)
    np.testing.assert_allclose(
        ec.derived["pcm_bob_speed"] * 10.0, em.derived["pmm_bob_speed"], atol=1e-7
    )
    pf = ArenaProp(
        "P2",
        "pendulum",
        clicks=(_ck(200, 260), _ck(200, 120)),
        params=(("freq_hz", 0.5),),
        units="",
        camera="camA",
    )
    assert pf.plane_to_pixel(0.0, 0.0, "camA") == pytest.approx((200.0, 120.0))
    assert len(pfc.derived_specs_for_prop(pf)) == 3
    p0 = ArenaProp("P0", "pendulum", clicks=(_ck(50, 50), _ck(50, 50)), camera="camA")
    assert p0.pixels_to_plane(np.array([[50.0, 50.0]]), "camA") is None


def test_arena_zone_holes_and_barnes_target_priority() -> None:
    with pytest.raises(PropModelError):
        ArenaZone("bh", "B", ((0, 0), (10, 0), (0, 10)), holes=(((0, 0), (1, 0)),))
    sq = ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0))
    assert pkh.polygon_centroid_with_holes(sq, (sq,)) == pytest.approx((5.0, 5.0))
    assert pkh._poly_area_centroid(((0.0, 0.0), (5.0, 0.0), (10.0, 0.0)))[0] == 0.0

    box = ArenaProp(
        "BH",
        "open_field_box",
        params=(("width", 400.0), ("length", 400.0), ("border_fraction", 0.25)),
    )
    border = next(z for z in box.zones() if z.zone_id == "border")
    q_pts = np.array([[50.0, 50.0], [200.0, 200.0]])
    ins, ed = pai._winding_and_edge_dist(q_pts, border.polygon, border.holes)
    assert bool(ins[0]) is True and bool(ins[1]) is False and ed[0] == pytest.approx(50.0)

    bpts = ((450.0, 0.0, 0.0), (0.0, 450.0, 0.0), (-450.0, 0.0, 0.0), (0.0, -450.0, 0.0))
    barnes = ArenaProp(
        "B1", "barnes", points_3d=bpts, params=(("hole_count", 8.0), ("target_hole", 2.0))
    )
    th_z = next(z for z in barnes.zones() if z.zone_id == "target_hole")
    th_c = barnes.plane_to_3d(*th_z.centroid())
    assert th_c is not None
    rb = paf.evaluate_physical_mapped_pose(
        np.array([0]), np.array([0.0]), {"body": np.asarray([th_c])}, arena=barnes
    )
    assert int(rb.form_channels["active_zone_id"][0]) == rb.zone_names.index("target_hole") + 1


def test_1pt_ladder_slips_world_per_unit_and_dynamic_3d_interactions() -> None:
    c1, c2 = _cam("camA", tx=-90.0, ry=0.14), _cam("camB", tx=90.0, ry=-0.14)
    lad = pp.Ladder(
        "Footholds",
        (
            pp.LadderStep("f1", "F1", (_sp(c1, c2, 0.0, 0.0, 0.0),)),
            pp.LadderStep("f2", "F2", (_sp(c1, c2, 40.0, 0.0, 4.0),)),
            pp.LadderStep("fm", "FM", (_sp(c1, c2, 80.0, 0.0, 8.0),), irregular="missing"),
            pp.LadderStep("fr", "FR", (_sp(c1, c2, 120.0, 0.0, 35.0),), irregular="raised"),
        ),
        units="mm",
        pattern=pp.RungPattern("f1", "f2", 6, between_endpoints=False),
    )
    assert len(ls.lay_out_rungs(lad).generated) == 2
    assert not any(np.allclose(p, [80, 0, 8], atol=1e-2) for p in pai._sample_prop_locus_3d(lad)[0])
    assert float(pai._slip_plane_for(lad, 5.0)[1][2]) > 0.95  # type: ignore[index]
    l1 = pp.Ladder("L1", (pp.LadderStep("s1", "S1", (_sp(c1, c2, 0, 0, 0),), irregular="raised"),))
    assert pai._slip_plane_for(l1, 5.0)[1] is not None
    lv = pp.Ladder(
        "LV",
        (
            pp.LadderStep("a", "A", (_sp(c1, c2, 0, 0, 0),)),
            pp.LadderStep("b", "B", (_sp(c1, c2, 0, 0, 50),)),
        ),
    )
    assert pai._slip_plane_for(lv, 5.0)[1] is not None
    lm = pp.Ladder("LM", (pp.LadderStep("m", "M", (_sp(c1, c2, 0, 0, 0),), irregular="missing"),))
    ri_m = pai.compute_prop_animal_interactions(lm, np.array([0.0, 0.1]), {"paw": np.zeros((2, 3))})
    assert ri_m.proposed_markers == ()


def test_wheel_world_per_unit_and_dynamic_3d_interactions() -> None:
    c1, c2 = _cam("camA", tx=-90.0, ry=0.14), _cam("camB", tx=90.0, ry=-0.14)
    wh = _wheel("W1", world_r=100.0, spec_r=10.0)
    paw3 = np.array([[200.0, 0.0, 0.0], [math.nan, 0.0, 0.0], [0.0, 200.0, 0.0]])
    rw = pai.compute_prop_animal_interactions(
        wh, np.array([0.0, 0.5, 1.0]), {"snout": paw3}, wheel_turn_deg=np.array([0.0, 15.0, 45.0])
    )
    assert rw.channels["snout_dist_to_w1"][0] == pytest.approx(10.0, abs=0.5)
    assert rw.units["snout_dist_to_w1"] == "cm"

    ts2, sn = np.array([0.0, 0.25]), {"snout": np.array([[10.0, 0.0, 0.0], [10.0, 0.0, 0.0]])}
    for dp in (
        ArenaProp("R3", "rotarod", points_3d=((0.0, 0.0, 0.0), (200.0, 0.0, 0.0))),
        ArenaProp("P3", "pendulum", points_3d=((0.0, 0.0, 200.0), (0.0, 0.0, 0.0))),
    ):
        ri_dp = pai.compute_prop_animal_interactions(dp, ts2, sn)
        assert np.all(np.isfinite(list(ri_dp.channels.values())[0]))
    r3 = br.BeltRollers((0.0, 0.0, 0.0), (100.0, 0.0, 0.0), 15.0, 30.0, (0.0, 0.0, 1.0))
    vfs = (
        pp.BeltVisualFrame(0, _sp(c1, c2, *r3.point_at(10))),
        pp.BeltVisualFrame(1, _sp(c1, c2, *r3.point_at(40))),
    )
    trk3 = pp.BeltTrack(tuple(r3.point_at(s) for s in r3.sample_distances()), True)
    bv = pp.BeltProp(
        "BV3",
        trk3,
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=0,
        visual_frames=vfs,
        surface_width=r3.width,
        surface_normal=r3.top_normal,
        rollers=r3,
    )
    b_unsolved = dataclasses.replace(bv, visual_frames=(pp.BeltVisualFrame(0, _lp(10, 10)),))
    assert (
        pai.compute_prop_animal_interactions(b_unsolved, ts2, sn).channels["snout_dist_to_bv3"]
        is not None
    )
    rbv = pai.compute_prop_animal_interactions(bv, ts2, sn)
    assert rbv.channels["snout_dist_to_bv3"][0] < rbv.channels["snout_dist_to_bv3"][1]


def test_2d_pose_interactions_across_all_prop_kinds() -> None:
    c1, ts2 = _cam("camA", tx=-90.0, ry=0.14), np.array([0.0, 0.25])
    p2d = {
        "neck": np.array([[220.0, 220.0], [math.nan, 220.0]]),
        "snout": np.array([[240.0, 240.0], [math.nan, 240.0]]),
    }
    b1 = _side_belt("B1C", "camA")
    assert pai.compute_prop_animal_interactions(b1, ts2, {"snout": np.zeros((2, 3))}).channels == {}

    l2 = pp.Ladder(
        "L2D",
        (
            pp.LadderStep("r1", "R1", (_lp(100, 200), _lp(140, 200))),
            pp.LadderStep("r2", "R2", (_lp(100, 230), _lp(140, 230))),
            pp.LadderStep("rm", "RM", (_lp(100, 260),), irregular="missing"),
        ),
        pattern=pp.RungPattern("r1", "r2", 4),
    )
    lp1 = pp.Ladder(
        "LP",
        (pp.LadderStep("p1", "P1", (_lp(100, 200),)), pp.LadderStep("p2", "P2", (_lp(120, 200),))),
        pattern=pp.RungPattern("p1", "p2", 4),
    )
    bl1 = pp.BallProp("Ball1C", pp.BallSurface((240.0, 240.0, 0.0), 30.0))
    bl3 = pp.BallProp("Ball3D", pp.BallSurface((0.0, 0.0, 0.0), 40.0), units="mm")
    k_mat = np.array([[300.0, 0.0, 120.0], [0.0, 300.0, 120.0], [0.0, 0.0, 1.0]])
    cx = CameraModel(
        "cx",
        (240, 240),
        k_mat,
        np.zeros(5),
        np.array([0.0, math.pi / 2.0, 0.0]),
        np.array([0.0, 0.0, 300.0]),
    )
    a3 = ArenaProp(
        "Box3D", "open_field_box", points_3d=((0, 0, 0), (200, 0, 0), (200, 200, 0), (0, 200, 0))
    )
    p1 = ArenaProp("P1C", "pendulum", clicks=(_ck(240, 150), _ck(240, 240)), camera="camA")
    wh = _wheel("W1", world_r=100.0, spec_r=10.0)
    for pt, cm in (
        (b1, None),
        (l2, None),
        (lp1, c1),
        (bl1, None),
        (bl3, c1),
        (bl3, cx),
        (a3, c1),
        (p1, None),
        (wh, c1),
    ):
        ri = pai.compute_prop_animal_interactions(pt, ts2, p2d, camera_model=cm)
        assert any(np.any(np.isfinite(v)) for k, v in ri.channels.items() if "_dist_to_" in k)
    ri_wn = pai.compute_prop_animal_interactions(wh, ts2, p2d, camera_model=None)
    assert "snout_dist_to_w1" in ri_wn.channels
    empty_l, _, _ = peh.sample_2d_prop_locus(pp.Ladder("E", ()), None, (np.empty((0, 3)), 0.0))
    assert empty_l.shape == (0, 2)


def test_cross_frame_physical_pose_distances() -> None:
    c1, fr, ts = _cam("camA", tx=-100.0, ry=0.15), np.array([0, 1]), np.array([0.0, 0.1])
    s_pts = ((-1000, -1000, 40), (-600, -1000, 40), (-600, -600, 40), (-1000, -600, 40))
    ar_s = ArenaProp("SA", "open_field_box", points_3d=s_pts, units="mm")
    wh = dataclasses.replace(_wheel("RunW", 40.0, 40.0), spec=wm.WheelSpec("RunW", 8, 40.0, "mm"))
    bcm = pp.BallProp("BallCM", pp.BallSurface((-90.0, -100.0, 4.0), 2.0), units="cm")
    tr3 = {"body": np.array([[-990.0, -990.0, 40.0], [-990.0, -990.0, 40.0]])}
    ra = paf.evaluate_physical_mapped_pose(fr, ts, tr3, arena=ar_s, props=(wh, bcm))
    assert float(ra.form_channels["dist_to_runw"][0]) > 1300.0
    assert float(ra.form_channels["dist_to_ballcm"][0]) < 150.0

    cal2 = _scale_cal()
    ba, bb = _side_belt("BeltA", "camA"), _side_belt("BeltB", "camB")
    la = pp.Ladder("LadA", (pp.LadderStep("s1", "S1", (_lp(150, 100, "camA"),)),))
    lb = pp.Ladder("LadB", (pp.LadderStep("s1", "S1", (_lp(150, 100, "camB"),)),))
    tr2 = {"body": np.array([[200.0, 120.0], [210.0, 120.0]])}
    rnc = paf.evaluate_physical_mapped_pose(
        fr, ts, tr2, calibration=cal2, props=(wh, ba, bb, la, lb)
    )
    assert np.all(np.isnan(rnc.form_channels["dist_to_runw"]))
    assert np.all(np.isfinite(rnc.form_channels["dist_to_belta"]))
    assert np.all(np.isnan(rnc.form_channels["dist_to_beltb"]))
    assert np.all(np.isfinite(rnc.form_channels["dist_to_lada"]))
    assert np.all(np.isnan(rnc.form_channels["dist_to_ladb"]))
    rcm = paf.evaluate_physical_mapped_pose(
        fr, ts, tr2, calibration=cal2, props=(wh,), camera_model=c1
    )
    assert np.all(np.isfinite(rcm.form_channels["dist_to_runw"]))


def test_prop_eval_helper_edge_branches() -> None:
    c1, c_back = _cam("camA", tx=-100.0, ry=0.15), _cam("camA", tz=-500.0)
    c_fold = _cam("cf", dist=(-3.0, 0.0, 0.0, 0.0, 0.0))
    s_pts = ((-1000, -1000, 40), (-600, -1000, 40), (-600, -600, 40), (-1000, -600, 40))
    ar_s = ArenaProp("SA", "open_field_box", points_3d=s_pts, units="mm")
    cks1 = (_ck(50, 50), _ck(350, 50), _ck(50, 350), _ck(350, 350))
    ar_1c = ArenaProp("A1", "open_field_box", clicks=cks1, camera="camA")
    cal2 = _scale_cal()
    s3 = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]])
    cal_3d = rc.fit_arena_3d_alignment("3d", s3, s3 * 2.0, fit_scale=True)
    bcm = pp.BallProp("BallCM", pp.BallSurface((0.0, 0.0, 0.0), 2.0), units="cm")
    wh, ba = _wheel("W1", 40.0, 40.0), _side_belt("BA", "camA")

    assert peh.map_1cam_prop_to_physical(ba, cal_3d, None) is None
    assert peh.map_1cam_prop_to_physical(wh, cal2, None) is None
    z1 = np.zeros((1, 3))
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "mm", True, cal_3d, None, None) is not None
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "cm", False, cal2, None, c_back) is None
    cal_no_a = dataclasses.replace(cal2, anchors=())
    assert (
        peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "cm", False, cal_no_a, None, c1) is not None
    )
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "mm", False, None, ar_1c, c1) is not None
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "mm", False, None, ar_1c, c_back) is None
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "mm", False, None, ar_1c, None) is None
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "mm", True, None, None, None) is not None
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "px", False, None, None, c1) is not None
    assert peh.transform_3d_locus_for_pose(bcm, z1, 2.0, "px", False, None, None, None) is None
    assert peh.sample_dynamic_3d_locus(ar_s, 0.0, 0.0) is None
    assert peh.sample_dynamic_3d_locus(bcm, 0.0, 0.0) is None
    assert peh.project_3d_points_to_camera(np.empty((0, 3)), c1).shape == (0, 2)
    assert peh.project_3d_points_to_camera(np.array([[9000.0, 9000.0, 0.0]]), c_fold).shape == (
        0,
        2,
    )
    assert peh.ray_plane_arena_uv(ar_1c, np.array([[100.0, 100.0]]), c1) is None
    for q_xy, q_cm in (
        (np.full((1, 2), np.nan), c1),
        (np.array([[5.0, 5.0]]), c_fold),
        (np.array([[240.0, 240.0]]), c_back),
    ):
        uv = peh.ray_plane_arena_uv(ar_s, q_xy, q_cm)
        assert uv is not None and np.all(np.isnan(uv))


def _stereo_rig() -> tuple[
    dict[str, CameraModel], dict[str, CameraModel], tuple[tuple[pp.StepClick, pp.StepClick], ...]
]:
    c1, c2 = _cam("camA", tx=-100.0, ry=0.15), _cam("camB", tx=100.0, ry=-0.15)
    c1s, c2s = (
        _cam("camA", tx=-100.0, tz=450.0, ry=0.15),
        _cam("camB", tx=100.0, tz=450.0, ry=-0.15),
    )
    pts = ((0.0, 0.0, 0.0), (160.0, 0.0, 0.0), (160.0, 60.0, 0.0), (0.0, 60.0, 0.0))
    groups = tuple(
        (
            _ck(*map(float, c1.project(np.asarray(p))[0])),
            _ck(*map(float, c2.project(np.asarray(p))[0]), "camB"),
        )
        for p in pts
    )
    return {"camA": c1, "camB": c2}, {"camA": c1s, "camB": c2s}, groups


def test_arena_anchor_click_roundtrip_and_reresolve(tmp_path: Path) -> None:
    cams, cams_c, groups = _stereo_rig()
    pts3 = triangulate_arena_clicks(groups, cams)
    pfile.write_prop(
        tmp_path, ArenaProp("MB", "open_field_box", points_3d=pts3, anchor_clicks=groups)
    )
    loaded, issues = pfile.read_props(tmp_path)
    assert issues == [] and isinstance(loaded[0], ArenaProp) and len(loaded[0].anchor_clicks) == 4
    ck_bad = {"anchor": -1, "camera": "c", "frame": 0, "x": 1.0, "y": 2.0}
    with pytest.raises(PropModelError, match="negative"):
        apio.parse_arena_document({"name": "b"}, {"arena": {"shape": "beam", "click": [ck_bad]}})
    ar_re = pfile.resolve_with_calibration(loaded[0], cams_c)
    assert isinstance(ar_re, ArenaProp) and not np.allclose(ar_re.points_3d, loaded[0].points_3d)
    assert pfile.resolve_with_calibration(ArenaProp("NoCk", "beam"), cams_c).name == "NoCk"
