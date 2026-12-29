"""Regression tests for D-262 physical-prop core, timing, persistence, and CSV audit fixes."""

from __future__ import annotations

import csv
import dataclasses
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from avialsync.core import wheel_fit, wheel_fit_labelled
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.belt_rollers import BeltSideView, rollers_from_corners, side_rollers
from avialsync.core.calibration import CameraModel, ImageCorrection
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.commands import (
    RemoveSourceCommand,
    SetPhysicalPropCommand,
    SetWheelCommand,
)
from avialsync.core.document import Document, SourceRecord
from avialsync.core.errors import (
    PropModelError,
    PropMotionCalibrationError,
    RotaryCalibrationError,
)
from avialsync.core.ladder_support import _Lattice, lay_out_rungs, rung_places
from avialsync.core.physical_props import (
    BallBinding,
    BallProp,
    BallSurface,
    BallVisualFrame,
    BeltProp,
    BeltTrack,
    BeltVisualFrame,
    Ladder,
    LadderPoint,
    LadderStep,
    MotionCheck,
    PropStore,
    RungPattern,
    StepClick,
    UnitQuaternion,
)
from avialsync.core.plane_view import PlaneView
from avialsync.core.prop_context import PropCamera, PropContext
from avialsync.core.prop_file import (
    prop_path,
    read_prop_records,
    read_props,
    write_prop,
    write_removed,
)
from avialsync.core.prop_motion_calibration import fit_ball_motion
from avialsync.core.prop_tracking_eval import evaluate_prop_3d, project_prop_to_camera
from avialsync.core.prop_tracking_export import (
    is_prop_tracking_3d_csv,
    prop_2d_csv_path,
    write_prop_3d_csv,
)
from avialsync.core.prop_tracking_kinematics import (
    enforce_quaternion_hemisphere,
    finite_gradient,
    quaternion_angular_speed,
)
from avialsync.core.prop_tracking_selection import (
    derived_specs_for_prop,
    disambiguated_derived_prefix,
    ladder_2d_feature_pixels,
    prop_features_for,
    prop_has_3d_geometry,
    sanitize_feature_token,
)
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.rotary_calibration import RotaryObservation, fit_periodic_rotary
from avialsync.core.rotary_motion import PeriodicRotaryMotion, RotaryHarmonic
from avialsync.core.timeline import TimeMap
from avialsync.core.visual_prop_tracking import (
    AMBIGUOUS_CROSSING,
    INCONSISTENT_VIEWS,
    ball_visual_problem,
    belt_visual_problem,
)
from avialsync.core.wheel import (
    ClickResidual,
    EncoderBinding,
    EndClick,
    Wheel,
    WheelFit,
    WheelGeometry,
    WheelSpec,
)
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.prop_file_worker import PropFileReadWorker
from avialsync.engine.prop_tracking_job import (
    PropTrackingJob,
    evaluate_prop_job_3d,
    run_prop_tracking_job,
)
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from tests.wheel_fixture import CAMERAS, TRUTH, clicks_for


def _distorted_camera() -> CameraModel:
    return CameraModel(
        name="Wide",
        size=(1280, 960),
        matrix=np.array([[800.0, 0.0, 640.0], [0.0, 800.0, 480.0], [0.0, 0.0, 1.0]]),
        distortions=np.array([-0.28, 0.07, 0.002, -0.001, 0.0]),
        rotation=np.array([0.05, -0.08, 0.02]),
        translation=np.array([0.0, 0.0, 400.0]),
        correction=ImageCorrection(
            affine=((1.002, 0.001, -1.5), (-0.001, 0.999, 2.0), (0.0, 0.0, 1.0))
        ),
    )


def _stereo_point(world: tuple[float, float, float]) -> LadderPoint:
    pt = LadderPoint()
    for idx, cam_name in enumerate(("Front", "Left")):
        px, py = CAMERAS[cam_name].project(np.asarray(world, dtype=np.float64))[0]
        pt = pt.with_click(StepClick(cam_name, idx, float(px), float(py)))
    return pt.resolved(CAMERAS)


def test_plane_view_ladder_and_side_belt_undistort_barrel_lens() -> None:
    cam = _distorted_camera()
    plane_pts = ((0.0, 0.0), (120.0, 0.0), (0.0, 40.0), (120.0, 40.0))
    world_corners = np.array([[u - 60.0, v - 80.0, 0.0] for u, v in plane_pts], dtype=np.float64)
    img_pts = [(float(p[0]), float(p[1])) for p in cam.project(world_corners)]

    raw_view = PlaneView(plane_pts, img_pts)
    lens_view = PlaneView(plane_pts, img_pts, camera=cam)
    query_uv = (60.0, 200.0)
    truth_px = cam.project(np.array([[query_uv[0] - 60.0, query_uv[1] - 80.0, 0.0]]))[0]
    raw_px = raw_view.pixel(*query_uv)
    lens_px = lens_view.pixel(*query_uv)
    assert raw_px is not None and lens_px is not None
    assert math.hypot(lens_px[0] - truth_px[0], lens_px[1] - truth_px[1]) < 0.05
    assert math.hypot(raw_px[0] - truth_px[0], raw_px[1] - truth_px[1]) > 5.0
    recovered_uv = lens_view.plane(*lens_px)
    assert recovered_uv is not None
    assert recovered_uv == pytest.approx(query_uv, abs=1e-3)

    # BeltSideView supports both 1-arg camera_model and 2-arg (rollers, camera_model)
    rollers = side_rollers(120.0, 40.0, 20.0)
    side_view = BeltSideView("Wide", 0, (img_pts[0], img_pts[1], img_pts[2], img_pts[3]))
    belt = BeltProp(
        "SideBelt",
        BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True),
        "mm",
        surface_width=20.0,
        surface_normal=(0.0, 1.0, 0.0),
        rollers=rollers,
        side_view=side_view,
    )
    assert belt.side_view is not None
    assert belt.side_view.plane_view(cam).pixel(*query_uv) == pytest.approx(lens_px, abs=1e-6)
    assert belt.side_view.plane_view(camera_model=cam).pixel(*query_uv) == pytest.approx(
        lens_px, abs=1e-6
    )

    # 1-camera Ladder lay_out_rungs threads camera_model into PlaneView
    s0 = LadderStep(
        "s0",
        "Rung 1",
        (
            LadderPoint().with_click(StepClick("Wide", 0, *img_pts[0])),
            LadderPoint().with_click(StepClick("Wide", 0, *img_pts[1])),
        ),
    )
    s1 = LadderStep(
        "s1",
        "Rung 2",
        (
            LadderPoint().with_click(StepClick("Wide", 0, *img_pts[2])),
            LadderPoint().with_click(StepClick("Wide", 0, *img_pts[3])),
        ),
    )
    ladder = Ladder("WideLadder", (s0, s1), pattern=RungPattern("s0", "s1", 4))
    layout = lay_out_rungs(ladder, camera="Wide", camera_model=cam)
    assert len(layout.generated) == 2
    rung4_left = layout.generated[1][1][0]
    truth_r4 = cam.project(np.array([[-60.0, 120.0 - 80.0, 0.0]]))[0]
    assert rung4_left is not None
    assert math.hypot(rung4_left[0] - truth_r4[0], rung4_left[1] - truth_r4[1]) < 0.05


def test_ladder_3d_oblique_lattice_spacing_and_extreme_stereo_rejection() -> None:
    # Skewed wide rungs: across=(0, 60, 0), pitch=(15, 25, 0) -> across @ pitch = 1500 != 0
    a0, b0 = (0.0, 0.0, 50.0), (0.0, 60.0, 50.0)
    a1, b1 = (15.0, 25.0, 50.0), (15.0, 85.0, 50.0)
    lattice = _Lattice(a0, b0, a1, b1)
    assert lattice.spacing(a0) == pytest.approx(0.0, abs=1e-12)
    assert lattice.spacing(b0) == pytest.approx(0.0, abs=1e-12)
    assert lattice.spacing(a1) == pytest.approx(1.0, abs=1e-12)
    assert lattice.spacing(b1) == pytest.approx(1.0, abs=1e-12)

    steps = [[a0, b0], [a1, b1]]
    places = rung_places(steps, (0, 1, 4))
    assert places == pytest.approx((0.0, 1.0), abs=1e-12)
    layout = lay_out_rungs(steps, (0, 1, 4), places)
    assert [num for num, _pts in layout.generated] == [3, 4]

    # Extreme stereo click mismatch (> 50 px) is rejected by LadderPoint.resolved
    p_front = CAMERAS["Front"].project(np.array([[0.0, 0.0, 50.0]]))[0]
    p_left = CAMERAS["Left"].project(np.array([[0.0, 0.0, 50.0]]))[0]
    wild = (
        LadderPoint()
        .with_click(StepClick("Front", 0, float(p_front[0]), float(p_front[1])))
        .with_click(StepClick("Left", 0, float(p_left[0] + 400.0), float(p_left[1] - 350.0)))
    )
    resolved = wild.resolved(CAMERAS)
    assert resolved.xyz is None and resolved.issue == "invalid_solution"

    belt = BeltProp(
        "WildBelt",
        BeltTrack(((0.0, 0.0, 50.0), (40.0, 0.0, 50.0))),
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=0,
        visual_frames=(BeltVisualFrame(0, wild),),
    )
    assert belt_visual_problem(belt, 0, CAMERAS) == INCONSISTENT_VIEWS

    surf = BallSurface((0.0, 0.0, 50.0), 25.0)
    ok_pt = _stereo_point((25.0, 0.0, 50.0))
    ball = BallProp(
        "WildBall",
        surf,
        "mm",
        visual_reference_frame=0,
        visual_frames=(BallVisualFrame(0, (wild, ok_pt, ok_pt)),),
    )
    assert ball_visual_problem(ball, 0, CAMERAS) == INCONSISTENT_VIEWS


def test_wheel_validation_bounded_cheiral_fit_and_labelled_dropped_third(tmp_path: Path) -> None:
    with pytest.raises(PropModelError):
        WheelSpec("w", 0)
    with pytest.raises(PropModelError):
        WheelSpec("w", True)  # type: ignore[arg-type]
    with pytest.raises(PropModelError):
        WheelGeometry((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 0.0), 50.0, 10.0, 12)
    with pytest.raises(PropModelError):
        WheelGeometry((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), -5.0, 10.0, 12)
    with pytest.raises(PropModelError):
        WheelGeometry((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), 50.0, -1.0, 12)

    # Non-unit/non-orthogonal stored vectors orthonormalize cleanly in basis()
    skew_geom = WheelGeometry((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.2, 3.0, 0.0), 50.0, 10.0, 12)
    bx, by, bz = skew_geom.basis()
    assert np.linalg.norm(bx) == pytest.approx(1.0)
    assert np.linalg.norm(by) == pytest.approx(1.0)
    assert np.linalg.norm(bz) == pytest.approx(1.0)
    assert abs(float(bx @ bz)) < 1e-12

    # Damaged bar_count = 0 TOML produces a PropFileIssue instead of ZeroDivisionError
    wheel = Wheel(
        WheelSpec("w", 36),
        0,
        clicks_for([0, 1]),
        wheel_fit.fit_wheel(WheelSpec("w", 36), clicks_for([0, 1]), CAMERAS),
    )
    written = write_prop(tmp_path, wheel)
    written.write_text(
        written.read_text(encoding="utf-8").replace("bar_count = 36", "bar_count = 0"),
        encoding="utf-8",
    )
    props, issues, _tombs = read_prop_records(tmp_path)
    assert props == [] and len(issues) == 1 and issues[0].reason == "damaged"

    # Behind-camera triangulated points are rejected by _triangulated_bars
    cam_f = CAMERAS["Front"]
    cam_l = CAMERAS["Left"]
    c_f = -cam_f.rotation_matrix().T @ cam_f.translation
    behind_world = c_f - 30.0 * cam_f.rotation_matrix()[2]
    px_f = cam_f.project(behind_world)[0]
    px_l = cam_l.project(behind_world)[0]
    behind_click = (
        EndClick(0, "left")
        .with_view("Front", float(px_f[0]), float(px_f[1]))
        .with_view("Left", float(px_l[0]), float(px_l[1]))
    )
    assert wheel_fit._triangulated_bars([behind_click], CAMERAS) == {}

    # fit_labelled retains dropped_third when all attempts fail quality()
    good_2 = wheel_fit.fit_wheel(WheelSpec("w", 36), clicks_for([0, 1]), CAMERAS)
    noisy_2 = dataclasses.replace(good_2, residuals=(ClickResidual(0, "left", "Front", 25.0),))
    bad_3 = dataclasses.replace(good_2, residuals=(ClickResidual(0, "left", "Front", 120.0),))
    clicks_3 = clicks_for([0, 1, 2])
    labelled = wheel_fit_labelled.fit_labelled(
        WheelSpec("w", 36),
        clicks_3,
        CAMERAS,
        flipped=False,
        fitter=lambda _s, used, *_a, **_kw: bad_3 if len(used) == len(clicks_3) else noisy_2,
        quality=lambda _f, _u: "clicks_far_from_fit",
    )
    assert labelled.fit is noisy_2
    assert labelled.dropped_third is not None


def test_rotary_calibration_smooth_chord_outlier_and_narrow_sector_guard() -> None:
    truth = PeriodicRotaryMotion(
        gain=1.04,
        harmonics=(RotaryHarmonic(1, sine_degrees=0.6, cosine_degrees=-0.3),),
    )
    readings = np.linspace(0.0, 340.0, 15, dtype=np.float64)
    obs = [
        RotaryObservation(float(r), float(truth.relative_turn_degrees(float(r), 0.0) % 10.0))
        for r in readings
    ]
    # Inject a 4.9-degree outlier right at the cyclic half-period boundary
    obs[7] = RotaryObservation(obs[7].reading, (obs[7].angle_degrees + 4.9) % 10.0)
    proposal = fit_periodic_rotary(obs, 0.0, 10.0, initial_gain=1.0, harmonic_orders=(1,))
    assert proposal.motion_model.gain == pytest.approx(truth.gain, abs=0.01)

    # Narrow 12-degree sector with harmonics (1, 2) must be rejected for poor conditioning
    narrow_obs = [
        RotaryObservation(float(r), float((1.02 * r) % 10.0)) for r in np.linspace(0.0, 12.0, 13)
    ]
    with pytest.raises(RotaryCalibrationError, match="full encoder turn"):
        fit_periodic_rotary(narrow_obs, 0.0, 10.0, harmonic_orders=(1, 2))


def test_belt_collinearity_roller_ambiguity_and_ball_single_axis_and_invert_quat(
    tmp_path: Path,
) -> None:
    # Collinear belt corners rejected
    collinear = ((0.0, 0.0, 50.0), (10.0, 0.0, 50.0), (30.0, 0.0, 50.0), (40.0, 0.0, 50.0))
    with pytest.raises(PropModelError, match="one line"):
        rollers_from_corners(
            collinear, radius=5.0, centre_distance=40.0, viewpoint=(0.0, 0.0, 300.0)
        )

    # Thin roller belt midplane stereo point triggers AMBIGUOUS_CROSSING
    corners = ((0.0, -10.0, 50.0), (0.0, 10.0, 50.0), (80.0, -10.0, 50.0), (80.0, 10.0, 50.0))
    rollers, _span, _flat = rollers_from_corners(corners, 4.0, 80.0, (0.0, 0.0, 300.0))
    track = BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True)
    midplane_pt = _stereo_point((40.0, 0.0, 46.2))  # roller centres sit at z = 46.0 (h = +0.2)
    roller_belt = BeltProp(
        "ThinRollerBelt",
        track,
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=0,
        visual_frames=(BeltVisualFrame(0, midplane_pt, lap=0),),
        surface_width=rollers.width,
        surface_normal=rollers.top_normal,
        rollers=rollers,
    )
    assert belt_visual_problem(roller_belt, 0, CAMERAS) == AMBIGUOUS_CROSSING

    # Single-axis ball motion checks are rejected for rank deficiency
    surf = BallSurface((0.0, 0.0, 50.0), 30.0)
    mark_dir = (1.0, 0.0, 0.0)
    single_checks: list[MotionCheck] = []
    for idx, deg in enumerate((15.0, 30.0, 45.0, 60.0)):
        q_z = UnitQuaternion.about_axis((0.0, 0.0, 1.0), math.radians(deg))
        world_pt = surf.material_point(mark_dir, q_z)
        px = CAMERAS["Front"].project(np.asarray(world_pt))[0]
        single_checks.append(
            MotionCheck(
                idx + 1, "Front", float(px[0]), float(px[1]), 0.0, (q_z.w, q_z.x, q_z.y, q_z.z)
            )
        )
    ball_single = BallProp(
        "SingleAxisBall",
        surf,
        "mm",
        surface_marks=(mark_dir,),
        binding=BallBinding(
            "imu.csv", ("w", "x", "y", "z"), 0, UnitQuaternion.identity(), tuple(single_checks)
        ),
    )
    with pytest.raises(PropMotionCalibrationError, match="three orientation axes"):
        fit_ball_motion(ball_single, CAMERAS)

    # Passive world-to-body (invert_quaternion=True) round-trips TOML and aligns rotations
    q_ref_active = UnitQuaternion.about_axis((1.0, 0.0, 0.0), math.radians(35.0))
    q_now_active = UnitQuaternion.about_axis((0.0, 0.0, 1.0), math.radians(50.0)).composed(
        q_ref_active
    )
    true_world = surf.material_point(mark_dir, q_now_active.composed(q_ref_active.inverse()))

    inv_ball = BallProp(
        "PassiveBall",
        surf,
        "mm",
        surface_marks=(mark_dir,),
        binding=BallBinding(
            "imu.csv",
            ("w", "x", "y", "z"),
            0,
            q_ref_active.inverse(),
            invert_quaternion=True,
        ),
    )
    write_prop(tmp_path, inv_ball)
    reloaded, issues = read_props(tmp_path)
    assert issues == [] and len(reloaded) == 1
    loaded_ball = reloaded[0]
    assert isinstance(loaded_ball, BallProp) and loaded_ball.binding is not None
    assert loaded_ball.binding.invert_quaternion is True
    assert loaded_ball.material_point(q_now_active.inverse()) == pytest.approx(true_world, abs=1e-6)

    q_arr = np.array(
        [
            [q_ref_active.w, -q_ref_active.x, -q_ref_active.y, -q_ref_active.z],
            [q_now_active.w, -q_now_active.x, -q_now_active.y, -q_now_active.z],
        ]
    )
    ev = evaluate_prop_3d(
        loaded_ball, np.array([0, 1]), np.array([0.0, 0.1]), quaternion_samples=q_arr
    )
    np.testing.assert_allclose(ev.features_xyz["mark_0"][1], true_world, atol=1e-6)


def test_commands_selection_snapshots_1cam_ladder_and_derived_prefixes() -> None:
    doc = Document()
    state: dict[str, Any] = {"wheel": None, "prop": None, "sources": set(), "sel": {}}

    class _Target:
        def set_wheel(self, _name: str, val: Any) -> None:
            state["wheel"] = val

        def set_physical_prop(self, _name: str, val: Any) -> None:
            state["prop"] = val

        def add_source(self, rec: SourceRecord) -> None:
            state["sources"].add(rec.source_id)

        def remove_source(self, sid: str) -> None:
            state["sources"].discard(sid)

        def set_prop_tracking_selection(self, sel: dict[str, Any]) -> None:
            state["sel"] = dict(sel)

    target = _Target()
    w = Wheel(
        WheelSpec("Wheel X", 36, radius=10.0, units="cm"),
        0,
        clicks_for([0, 1]),
        wheel_fit.fit_wheel(WheelSpec("Wheel X", 36), clicks_for([0, 1]), CAMERAS),
    )
    before_sel = {"Wheel X": (("centre",), ("3d",), False)}
    state["wheel"] = w
    state["sel"] = dict(before_sel)

    cmd_w = SetWheelCommand(
        "Wheel X", before=w, after=None, before_prop_selection=before_sel, after_prop_selection={}
    )
    assert cmd_w.merge_with(cmd_w) is None
    doc.execute(cmd_w, target)  # type: ignore[arg-type]
    assert state["wheel"] is None and state["sel"] == {}
    doc.undo(target)  # type: ignore[arg-type]
    assert state["wheel"] == w and state["sel"] == before_sel

    lad = Ladder(
        "MonoLadder",
        (
            LadderStep(
                "r1",
                "Rung 1",
                (
                    LadderPoint().with_click(StepClick("Front", 0, 100.0, 200.0)),
                    LadderPoint().with_click(StepClick("Front", 0, 160.0, 200.0)),
                ),
            ),
            LadderStep(
                "r2",
                "Rung 2",
                (
                    LadderPoint().with_click(StepClick("Front", 0, 100.0, 240.0)),
                    LadderPoint().with_click(StepClick("Front", 0, 160.0, 240.0)),
                ),
            ),
        ),
        pattern=RungPattern("r1", "r2", 3),
    )
    cmd_p = SetPhysicalPropCommand(
        "MonoLadder",
        before=lad,
        after=None,
        label="Remove MonoLadder",
        before_prop_selection={"MonoLadder": (None, ("Front.mp4",), True)},
        after_prop_selection={},
    )
    doc.execute(cmd_p, target)  # type: ignore[arg-type]
    assert state["sel"] == {}
    doc.undo(target)  # type: ignore[arg-type]
    assert state["sel"] == {"MonoLadder": (None, ("Front.mp4",), True)}

    rec = SourceRecord("Front.mp4", "video", "Front.mp4")
    state["sources"].add("Front.mp4")
    cmd_s = RemoveSourceCommand(
        rec,
        before_prop_selection={"MonoLadder": (None, ("Front.mp4",), True)},
        after_prop_selection={"MonoLadder": (None, (), True)},
    )
    doc.execute(cmd_s, target)  # type: ignore[arg-type]
    assert state["sel"] == {"MonoLadder": (None, (), True)}
    doc.undo(target)  # type: ignore[arg-type]
    assert state["sel"] == {"MonoLadder": (None, ("Front.mp4",), True)}

    # 1-cam 2D Ladder feature catalog + 2D evaluation/projection (both call signatures)
    assert prop_has_3d_geometry(lad, CAMERAS) is False
    assert prop_has_3d_geometry(w, CAMERAS) is True
    specs_2d = prop_features_for(lad)
    fids_2d = [s.feature_id for s in specs_2d]
    assert {"rung_1_left", "rung_2_right", "est_rung_3_left"} <= set(fids_2d)
    assert len(ladder_2d_feature_pixels(lad, "Front")) == 6

    ev_lad = evaluate_prop_3d(lad, np.array([0, 1]), np.array([0.0, np.nan]))
    proj_a = project_prop_to_camera(lad, None, ev_lad, camera_name="Front")
    proj_b = project_prop_to_camera(lad, ev_lad, "Front", None)
    np.testing.assert_allclose(proj_a["est_rung_3_left"][0], (100.0, 280.0, 1.0), atol=1e-6)
    assert np.all(np.isnan(proj_a["est_rung_3_left"][1]))
    np.testing.assert_allclose(proj_a["est_rung_3_left"][0], proj_b["est_rung_3_left"][0])

    # Sanitization: "Wheel X" does not add _pt to derived prefix, while coordinate token still does
    assert sanitize_feature_token("marker_x") == "marker_x_pt"
    assert [c[0] for c in derived_specs_for_prop(w)][0] == "wheel_x_turn_deg"
    assert disambiguated_derived_prefix("Wheel-1", ["Wheel-1", "Wheel_1"]) == "wheel_1"
    assert disambiguated_derived_prefix("Wheel_1", ["Wheel-1", "Wheel_1"]) == "wheel_1_2"


def test_wheel_rim_speed_units_ball_occlusion_and_distortion_foldover() -> None:
    # Calibration in mm (TRUTH.radius == 100 mm), spec declared as 10 cm -> world_per_unit == 10
    wheel_cm = Wheel(
        spec=WheelSpec("WheelCm", 36, radius=10.0, units="cm"),
        frame=0,
        clicks=clicks_for([0, 1, 2]),
        fit=WheelFit(TRUTH, (0, 1, 2), (), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
        binding=EncoderBinding("enc.csv", "deg", reference_angle=0.0, sign=1.0),
    )
    ev = evaluate_prop_3d(
        wheel_cm,
        np.array([0, 1]),
        np.array([0.0, 1.0]),
        scalar_samples=np.array([0.0, 180.0]),
        scalar_reference=0.0,
    )
    # 180 deg/s = pi rad/s -> rim_speed in cm/s must be pi * 10.0 cm/s (NOT pi * 100.0!)
    np.testing.assert_allclose(ev.derived["wheelcm_rim_speed"], math.pi * 10.0, rtol=1e-6)
    assert ev.derived_units["wheelcm_rim_speed"] == "cm/s"
    assert ev.linear_unit == "cm"

    # BallProp surface mark self-occlusion: front hemisphere -> likelihood 1.0, back -> 0.0
    cam = CAMERAS["Front"]
    cam_pos = -cam.rotation_matrix().T @ cam.translation
    centre = np.array([0.0, 0.0, 50.0], dtype=np.float64)
    towards_cam = cam_pos - centre
    towards_cam /= np.linalg.norm(towards_cam)
    front_dir = (float(towards_cam[0]), float(towards_cam[1]), float(towards_cam[2]))
    ball = BallProp(
        "OccBall",
        BallSurface((0.0, 0.0, 50.0), 25.0),
        "mm",
        surface_marks=(front_dir,),
        binding=BallBinding("imu.csv", ("w", "x", "y", "z"), 0, UnitQuaternion.identity()),
    )
    perp_axis = np.cross(towards_cam, np.array([1.0, 0.0, 0.0]))
    perp_axis /= np.linalg.norm(perp_axis)
    q_180 = UnitQuaternion.about_axis(
        (float(perp_axis[0]), float(perp_axis[1]), float(perp_axis[2])), math.pi
    )
    q_samples = np.array([[1.0, 0.0, 0.0, 0.0], [q_180.w, q_180.x, q_180.y, q_180.z]])
    ev_ball = evaluate_prop_3d(
        ball, np.array([0, 1]), np.array([0.0, 0.1]), quaternion_samples=q_samples
    )
    proj_ball = project_prop_to_camera(ball, cam, ev_ball)
    assert proj_ball["mark_0"][0, 2] == pytest.approx(1.0)
    assert proj_ball["mark_0"][1, 2] == pytest.approx(0.0)

    # Radial distortion fold-over points (beyond d(r_d)/dr == 0) are masked to NaN
    barrel_cam = CameraModel(
        name="Barrel",
        size=(640, 480),
        matrix=np.array([[300.0, 0.0, 320.0], [0.0, 300.0, 240.0], [0.0, 0.0, 1.0]]),
        distortions=np.array([-0.5, 0.0, 0.0, 0.0, 0.0]),  # folds over at r^2 = 1 / 1.5 = 0.667
        rotation=np.zeros(3),
        translation=np.array([0.0, 0.0, 100.0]),
    )
    fold_ev = dataclasses.replace(
        ev_ball,
        features_xyz={"mark_0": np.array([[10.0, 0.0, 0.0], [300.0, 0.0, 0.0]])},
    )
    proj_fold = project_prop_to_camera(ball, barrel_cam, fold_ev)
    assert np.all(np.isfinite(proj_fold["mark_0"][0]))
    assert np.all(np.isnan(proj_fold["mark_0"][1]))


def test_sparse_visual_keyframes_vfr_lagrange_atan2_and_hemisphere_across_nan() -> None:
    # Sparse visual Belt keyframes at frames 0 and 4 (no clicks on frames 1..3)
    frames = np.arange(5, dtype=np.int64)
    times = np.array([0.0, 0.1, 0.2, 0.3, 0.4], dtype=np.float64)
    vis_belt = BeltProp(
        "SparseBelt",
        BeltTrack(((0.0, 0.0, 50.0), (50.0, 0.0, 50.0)), closed=False),
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=0,
        visual_frames=(
            BeltVisualFrame(0, _stereo_point((5.0, 0.0, 50.0))),
            BeltVisualFrame(4, _stereo_point((25.0, 0.0, 50.0))),
        ),
    )
    ev_belt = evaluate_prop_3d(vis_belt, frames, times, cameras=CAMERAS)
    np.testing.assert_allclose(
        ev_belt.derived["sparsebelt_travel"], [0.0, 5.0, 10.0, 15.0, 20.0], atol=1e-2
    )
    np.testing.assert_allclose(ev_belt.derived["sparsebelt_speed"], 50.0, atol=5e-2)
    np.testing.assert_allclose(
        ev_belt.features_xyz["surface_mark"][1:4],
        [[10.0, 0.0, 50.0], [15.0, 0.0, 50.0], [20.0, 0.0, 50.0]],
        atol=5e-2,
    )

    # Inter-trial timestamp gap between frames 0 and 4 blocks interpolation across the gap
    gapped_times = np.array([0.0, 0.1, 120.0, 120.1, 120.2], dtype=np.float64)
    ev_gapped = evaluate_prop_3d(vis_belt, frames, gapped_times, cameras=CAMERAS)
    assert np.all(np.isnan(ev_gapped.derived["sparsebelt_travel"][1:4]))
    assert np.all(np.isnan(ev_gapped.features_xyz["surface_mark"][1:4]))

    # Sparse visual Ball keyframes at frames 0 and 4 produce finite SLERP angular speed
    surf = BallSurface((0.0, 0.0, 50.0), 30.0)
    dirs = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    rot40 = UnitQuaternion.about_axis((0.0, 0.0, 1.0), math.radians(40.0))
    m0 = tuple(_stereo_point(surf.material_point(d, UnitQuaternion.identity())) for d in dirs)
    m4 = tuple(_stereo_point(surf.material_point(d, rot40)) for d in dirs)
    vis_ball = BallProp(
        "SparseBall",
        surf,
        "mm",
        visual_reference_frame=0,
        visual_frames=(
            BallVisualFrame(0, (m0[0], m0[1], m0[2])),
            BallVisualFrame(4, (m4[0], m4[1], m4[2])),
        ),
    )
    ev_vball = evaluate_prop_3d(vis_ball, frames, times, cameras=CAMERAS)
    np.testing.assert_allclose(ev_vball.derived["sparseball_angular_speed_deg_s"], 100.0, atol=0.5)
    for mid_i, deg_i in ((1, 10.0), (2, 20.0), (3, 30.0)):
        exp_pt = surf.material_point(
            dirs[0], UnitQuaternion.about_axis((0.0, 0.0, 1.0), math.radians(deg_i))
        )
        np.testing.assert_allclose(ev_vball.features_xyz["landmark_0"][mid_i], exp_pt, atol=0.15)

    # VFR 2nd-order Lagrange finite-difference exactness on quadratic v(t) = 3*t^2 + 2*t + 1
    vfr_t = np.array([0.0, 0.02, 0.09, 0.11, 0.20], dtype=np.float64)
    quad_v = 3.0 * vfr_t * vfr_t + 2.0 * vfr_t + 1.0
    grad = finite_gradient(quad_v, vfr_t)
    np.testing.assert_allclose(grad[1:-1], 6.0 * vfr_t[1:-1] + 2.0, atol=1e-12)

    # Micro-angle quaternion angular speed (1e-9 rad step where arccos(dot) loses precision)
    eps_rad = 1e-9
    q_micro = np.array(
        [[1.0, 0.0, 0.0, 0.0], [math.cos(eps_rad / 2.0), 0.0, 0.0, math.sin(eps_rad / 2.0)]]
    )
    spd_micro = quaternion_angular_speed(q_micro, np.array([0.0, 1e-3]))
    np.testing.assert_allclose(spd_micro, math.degrees(eps_rad) / 1e-3, rtol=1e-5)

    # enforce_quaternion_hemisphere bridges across NaN dropout rows
    q_nan_flip = np.array([[1.0, 0.0, 0.0, 0.0], [np.nan] * 4, [-0.99, 0.0, 0.0, -0.141]])
    enforce_quaternion_hemisphere(q_nan_flip)
    assert q_nan_flip[2, 0] > 0.98


def test_channel_reader_gap_nan_parity_quat_timestamp_sync_and_ref_frame_gaps(
    tmp_path: Path,
) -> None:
    # 1. MappedChannelReader & _interpolate_column UTC post-gap ULP slack & NaN dropout parity
    cdir = tmp_path / "reader_cache"
    cdir.mkdir()
    t_arr = np.array([0.0, 0.1, 0.2, 10.0, 10.1], dtype=np.float64)
    v_arr = np.array([1.0, np.nan, 3.0, 4.0, 5.0], dtype=np.float64)
    PyramidBuilder(cdir, "ch").build_and_save(t_arr, v_arr)
    pyr = PyramidReader(cdir, "ch")
    try:
        tm_utc = TimeMap(offset=1_700_000_000.123456, drift_ms_per_hour=15.0)
        mapped = MappedChannelReader(pyr, tm_utc, "src.csv")
        assert mapped.available_sample_at(tm_utc.to_master(10.0 - 1e-4)) is None
        assert mapped.available_sample_at(tm_utc.to_master(10.0)) == (3, 4.0)
        assert mapped.interpolated_sample_at(tm_utc.to_master(0.05)) == pytest.approx(1.0)
        assert mapped.interpolated_sample_at(tm_utc.to_master(0.1)) is None
        assert mapped.interpolated_sample_at(tm_utc.to_master(10.05)) == pytest.approx(4.5)
    finally:
        pyr.close()

    # 2. Quaternion channel timestamp verification when qz drops an intermediate sample
    q_dir = tmp_path / "quat_sync"
    q_dir.mkdir()
    t_full = np.array([0.0, 0.1, 0.2, 0.3], dtype=np.float64)
    t_drop = np.array([0.0, 0.2, 0.3], dtype=np.float64)
    PyramidBuilder(q_dir, "qw").build_and_save(t_full, np.ones(4))
    PyramidBuilder(q_dir, "qx").build_and_save(t_full, np.zeros(4))
    PyramidBuilder(q_dir, "qy").build_and_save(t_full, np.zeros(4))
    PyramidBuilder(q_dir, "qz").build_and_save(t_drop, np.zeros(3))
    q_refs = tuple(
        ReaderReference(cache_dir=q_dir, channel_id=c, time_map=TimeMap(), source_id="imu.csv")
        for c in ("qw", "qx", "qy", "qz")
    )
    ball = BallProp(
        "SyncBall",
        BallSurface((0.0, 0.0, 50.0), 20.0),
        "mm",
        surface_marks=((1.0, 0.0, 0.0),),
        binding=BallBinding("imu.csv", ("qw", "qx", "qy", "qz"), 0, UnitQuaternion.identity()),
    )
    ev_q = evaluate_prop_job_3d(
        PropTrackingJob(
            target=tmp_path / "syncball_prop_3d.csv",
            prop=ball,
            selected_features=("mark_0",),
            frame_times=t_full,
            quaternion_channels=q_refs,  # type: ignore[arg-type]
            reference_master_time=0.0,
        )
    )
    assert np.all(np.isfinite(ev_q.features_xyz["mark_0"][0]))
    assert np.all(np.isnan(ev_q.features_xyz["mark_0"][1]))
    assert np.all(np.isfinite(ev_q.features_xyz["mark_0"][2]))
    assert np.all(np.isfinite(ev_q.features_xyz["mark_0"][3]))

    # 3. _resolve_reference_frames does not hold visual props across reference-camera FrameGaps
    ref_times = np.array([0.0, 0.1, 0.2, 60.0, 60.1], dtype=np.float64)
    sec_times = np.array([0.2, 30.0, 60.0], dtype=np.float64)
    vis_belt = BeltProp(
        "GapBelt",
        BeltTrack(((0.0, 0.0, 50.0), (40.0, 0.0, 50.0)), closed=False),
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=2,
        visual_frames=(BeltVisualFrame(2, _stereo_point((10.0, 0.0, 50.0))),),
        context=PropContext(
            cameras=(PropCamera.capture("Front.mp4", CAMERAS["Front"]),),
            reference_camera="Front",
        ),
    )
    ev_gap = evaluate_prop_job_3d(
        PropTrackingJob(
            target=tmp_path / "gap_prop_2d.csv",
            prop=vis_belt,
            selected_features=("surface_mark",),
            export_2d=True,
            camera=CAMERAS["Left"],
            camera_name="Left",
            cameras_3d=CAMERAS,
            frame_times=sec_times,
            ref_frame_times=ref_times,
        )
    )
    assert np.all(np.isfinite(ev_gap.features_xyz["surface_mark"][0]))
    assert np.all(np.isnan(ev_gap.features_xyz["surface_mark"][1]))


def test_tombstones_casefold_safe_name_and_unit_roundtrip(tmp_path: Path) -> None:
    # _safe_name rejects DEL (0x7F), bidi format chars, CONIN$, and >255-byte names
    for bad in ("bad\x7fname", "rtl\u202ename", "CONIN$", "a" * 250):
        with pytest.raises(PropModelError):
            prop_path(tmp_path, bad)

    # PropStore.load deduplicates case-colliding names
    store = PropStore()
    store.load((Ladder("Arm"), Ladder("arm", units="mm")))
    assert len(store) == 1 and store.get("Arm") is not None

    # Local tombstone (removed = true) blocks ancestor resurrection (case-insensitively)
    rec_root = tmp_path / "experiment"
    anc_pose = rec_root / "pose-3d"
    local_dir = rec_root / "trial_1"
    local_pose = local_dir / "pose-3d"
    vid = local_dir / "Front.mp4"
    local_dir.mkdir(parents=True)
    vid.write_bytes(b"stub")

    anc_prop = Ladder(
        "Walkway",
        context=PropContext(cameras=(PropCamera.capture(str(vid), CAMERAS["Front"]),)),
    )
    write_prop(anc_pose, anc_prop)
    (anc_pose / "broken_prop.toml").write_text("[prop\n", encoding="utf-8")
    write_prop(local_pose, Ladder("walkway"))
    write_removed(local_pose, "walkway")

    worker = PropFileReadWorker(local_pose, sources=(str(vid),))
    found_props, found_issues = worker._read_recording()
    assert found_props == []
    assert any(iss.filename == "broken_prop.toml" for iss in found_issues)

    # Unit round-trip ("cm" and unitless "") + custom filename is_prop_tracking_3d_csv
    for declared_unit, expected_speed_unit in (("cm", "cm/s"), ("", "units/s")):
        belt = BeltProp(
            f"Belt_{declared_unit or 'raw'}",
            BeltTrack(((0.0, 0.0, 50.0), (40.0, 0.0, 50.0)), False),
            declared_unit,
            (1.0, 0.0, 0.0),
            visual_reference_frame=0,
            visual_frames=(
                BeltVisualFrame(0, _stereo_point((5.0, 0.0, 50.0))),
                BeltVisualFrame(1, _stereo_point((15.0, 0.0, 50.0))),
            ),
        )
        ev = evaluate_prop_3d(belt, np.array([0, 1]), np.array([0.0, 0.5]), cameras=CAMERAS)
        custom_csv = tmp_path / f"custom_{declared_unit or 'raw'}.csv"
        write_prop_3d_csv(custom_csv, ev)
        assert is_prop_tracking_3d_csv(custom_csv) is True
        comp = json.loads(companion_path(custom_csv).read_text(encoding="utf-8"))
        assert comp["linear_unit"] == declared_unit
        assert comp["artifact_kind"] == "prop_tracking_3d"

        loader = AOLEksLoader()
        assert loader.can_open(custom_csv) == pytest.approx(0.95)
        loader.open(custom_csv, {"fps": 30.0})
        ch_units = {ch.name: ch.unit for ch in loader.channels()}
        assert ch_units["surface_mark_x"] == declared_unit
        prefix = sanitize_feature_token(belt.name, "prop", guard_axis_suffix=False)
        assert ch_units[f"{prefix}_travel"] == declared_unit
        assert ch_units[f"{prefix}_speed"] == expected_speed_unit

    # Out-of-range template_2d frame indices are trimmed to valid video frames
    tpl = tmp_path / "Front_dlc.csv"
    tpl.write_text(
        "scorer,s,s,s\nbodyparts,p,p,p\ncoords,x,y,likelihood\n0,1,2,1\n2,3,4,1\n9,5,6,1\n",
        encoding="utf-8",
    )
    out_2d = prop_2d_csv_path(tmp_path / "Front.mp4", "Belt")
    static_belt = BeltProp("Belt", BeltTrack(((0.0, 0.0, 50.0), (20.0, 0.0, 50.0)), False), "mm")
    run_prop_tracking_job(
        PropTrackingJob(
            target=out_2d,
            prop=static_belt,
            selected_features=("vertex_0",),
            include_derived=False,
            export_2d=True,
            camera=CAMERAS["Front"],
            camera_name="Front",
            frame_times=np.array([0.0, 0.1, 0.2, 0.3]),
            template_2d=tpl,
        )
    )
    with open(out_2d, encoding="utf-8") as handle:
        exported_rows = list(csv.reader(handle))[3:]
    assert [int(r[0]) for r in exported_rows] == [0, 2]
