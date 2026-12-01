"""Exhaustive headless statement and branch coverage tests for core prop-tracking modules."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from avialsync.core.artifact_provenance import companion_path
from avialsync.core.belt_rollers import BeltSideView, side_rollers
from avialsync.core.physical_props import (
    BallBinding,
    BallProp,
    BallSurface,
    BallVisualFrame,
    BeltBinding,
    BeltProp,
    BeltTrack,
    BeltVisualFrame,
    Ladder,
    LadderPoint,
    LadderStep,
    RungPattern,
    StepClick,
    UnitQuaternion,
)
from avialsync.core.prop_tracking_eval import (
    PropEvaluated3D,
    evaluate_prop_3d,
    project_prop_to_camera,
)
from avialsync.core.prop_tracking_export import (
    is_prop_tracking_csv_path,
    prop_2d_csv_path,
    prop_3d_csv_path,
    write_prop_2d_csv,
    write_prop_3d_csv,
)
from avialsync.core.prop_tracking_kinematics import (
    enforce_quaternion_hemisphere,
    finite_gradient,
    parse_wheel_bar_index,
    quaternion_angular_speed,
    wheel_facing_matrix,
)
from avialsync.core.prop_tracking_selection import (
    PropTrackingConfig,
    PropTrackingSelectionStore,
    derived_specs_for_prop,
    generated_ladder_rungs,
    is_derived_prop_channel,
    prop_features_for,
    sanitize_feature_token,
)
from avialsync.core.wheel import EncoderBinding, Wheel, WheelFit, WheelSpec
from tests.wheel_fixture import CAMERAS, TRUTH, clicks_for


def _stereo_point(world: tuple[float, float, float]) -> LadderPoint:
    point = LadderPoint()
    for idx, name in enumerate(("Front", "Left")):
        px, py = CAMERAS[name].project(np.asarray(world, dtype=np.float64))[0]
        point = point.with_click(StepClick(name, idx, float(px), float(py)))
    return point.resolved(CAMERAS)


def _mono_point(world: tuple[float, float, float]) -> LadderPoint:
    px, py = CAMERAS["Front"].project(np.asarray(world, dtype=np.float64))[0]
    return LadderPoint().with_click(StepClick("Front", 0, float(px), float(py)))


def _wheel(*, with_encoder: bool = True, units: str = "mm", frame: int = 0) -> Wheel:
    binding = (
        EncoderBinding(source_id="enc.csv", channel="deg", reference_angle=10.0, sign=1.0)
        if with_encoder
        else None
    )
    return Wheel(
        spec=WheelSpec(name="Wheel_X", bar_count=6, radius=100.0, units=units),
        frame=frame,
        clicks=clicks_for([0, 1, 2]),
        fit=WheelFit(
            geometry=TRUTH,
            indices=(0, 1, 2),
            residuals=(),
            spacing_deg=(0.0, 0.0, 0.0),
            parallel_deg=(0.0, 0.0, 0.0),
        ),
        binding=binding,
    )


def test_tokens_and_derived_unit_helpers() -> None:
    assert sanitize_feature_token("   !!!  ", "fallback_id") == "fallback_id"
    assert sanitize_feature_token("marker_x") == "marker_x_pt"
    assert sanitize_feature_token("marker_y") == "marker_y_pt"
    assert sanitize_feature_token("marker_z") == "marker_z_pt"
    assert sanitize_feature_token("Rung #1") == "rung_1"

    assert is_derived_prop_channel("turn_deg") == "deg"
    assert is_derived_prop_channel("wheel_rim_speed") == ""
    assert is_derived_prop_channel("wheel_rim_speed", {"wheel_rim_speed": "cm/s"}) == "cm/s"
    assert is_derived_prop_channel("belt_travel", {"other": "m"}) == ""
    assert is_derived_prop_channel("nose_x") is None

    assert derived_specs_for_prop(_wheel(units=""))[2][2] == "units/s"
    static_belt = BeltProp("StaticBelt", BeltTrack(((0.0, 0.0, 0.0), (10.0, 0.0, 0.0)), False))
    assert derived_specs_for_prop(static_belt) == ()
    unitless_belt = BeltProp(
        "UnitlessBelt",
        BeltTrack(((0.0, 0.0, 0.0), (20.0, 0.0, 0.0)), False),
        "",
        (1.0, 0.0, 0.0),
        BeltBinding("enc.csv", "d", 0, 0.0, 5.0, 1.0),
    )
    assert derived_specs_for_prop(unitless_belt)[1][2] == "units/s"
    static_ball = BallProp("StaticBall", BallSurface((0.0, 0.0, 0.0), 25.0))
    assert derived_specs_for_prop(static_ball) == ()


def test_selection_store_all_branches() -> None:
    store = PropTrackingSelectionStore()
    store.clear()
    store.relink({})
    store.relink({"a": "b"})
    store.forget_prop("missing")

    events: list[int] = []
    store.observe(lambda: events.append(1))
    c_empty = store.build_config(
        chosen_features=["", "centre"],
        all_features=(),
        chosen_targets=["", "3d"],
        all_targets=(),
        include_derived=True,
    )
    assert c_empty == PropTrackingConfig(
        features=("centre",), targets=("3d",), include_derived=True
    )
    assert (
        store.apply_snapshot(
            {
                "": (("centre",), ("3d",), True),
                "DefaultProp": (None, None, True),
                "PropA": (("centre",), None, True),
                "PropB": (None, ("3d", "/old/cam.mp4"), False),
            }
        )
        is True
    )
    assert store.apply_snapshot(store.snapshot()) is False
    assert store.selected_targets("PropA", ["3d", "/old/cam.mp4"]) == ("3d", "/old/cam.mp4")
    assert store.selected_targets("PropB", ["3d", "/old/cam.mp4"]) == ("3d", "/old/cam.mp4")
    assert store.selected_features("PropB", ["centre", "axle_left"]) == ("centre", "axle_left")

    store.relink({"/unmatched/cam.mp4": "/moved/cam.mp4"})
    store.relink({"/old/cam.mp4": "/new/cam.mp4"})
    serialized = store.to_dict()
    assert "features" in serialized["PropA"] and "targets" not in serialized["PropA"]
    assert "targets" in serialized["PropB"] and "features" not in serialized["PropB"]

    before_events = len(events)
    store.load(serialized)
    assert len(events) == before_events
    store.load(
        {
            "": {"include_derived": False},
            "bad": "not-a-mapping",
            "DefaultAgain": {"include_derived": True},
            "LoadedProp": {"features": ["centre"], "targets": ("3d",), "include_derived": False},
        }
    )
    assert list(store.snapshot()) == ["LoadedProp"]
    store.forget_prop("LoadedProp")
    assert store.snapshot() == {}
    store.load({"LoadedProp": {"include_derived": False}})
    store.load(None)
    assert store.snapshot() == {}
    store.apply_snapshot({"Temp": (None, None, False)})
    store.clear()
    assert store.snapshot() == {}


def test_ladder_features_and_eval_footholds_outlines_duplicates_and_unsolved() -> None:
    unsolved_step = LadderStep("u0", "Unsolved", (_mono_point((0.0, 0.0, 50.0)),))
    unsolved_outline = LadderStep(
        "u3",
        "OutlineUnsolved",
        (
            _mono_point((0.0, 0.0, 50.0)),
            _mono_point((5.0, 0.0, 50.0)),
            _mono_point((5.0, 5.0, 50.0)),
        ),
    )
    foothold_a = LadderStep("f0", "Step", (_stereo_point((0.0, 0.0, 50.0)),))
    foothold_b = LadderStep("f1", "Step", (_stereo_point((30.0, 0.0, 50.0)),))
    foothold_dup = LadderStep("f2", "Step", (_stereo_point((45.0, 0.0, 50.0)),))
    half_rung = LadderStep(
        "r_half",
        "HalfRung",
        (_stereo_point((10.0, -10.0, 50.0)), _mono_point((10.0, 10.0, 50.0))),
    )
    outline = LadderStep(
        "poly",
        "Platform",
        (
            _stereo_point((0.0, -5.0, 40.0)),
            _mono_point((5.0, -5.0, 40.0)),
            _stereo_point((5.0, 5.0, 40.0)),
        ),
    )
    ladder_footholds = Ladder(
        "FootholdLadder",
        (unsolved_step, unsolved_outline, foothold_a, foothold_b, foothold_dup, half_rung, outline),
        pattern=RungPattern(first="f0", second="f1", count=3, between_endpoints=True),
    )
    fids = [s.feature_id for s in prop_features_for(ladder_footholds, None)]
    assert {"step", "step_3", "step_4", "halfrung_left", "platform_pt_0", "est_step_2"} <= set(fids)
    assert "halfrung_right" not in fids and "platform_pt_1" not in fids

    ev = evaluate_prop_3d(
        ladder_footholds,
        np.array([0, 1], dtype=np.int64),
        np.array([0.0, 0.1], dtype=np.float64),
        cameras=None,
    )
    np.testing.assert_allclose(ev.features_xyz["est_step_2"][0], (15.0, 0.0, 50.0), atol=1e-3)

    bad_pat = Ladder(
        "BadPattern",
        (foothold_a,),
        pattern=RungPattern(first="f0", second="missing", count=3, between_endpoints=True),
    )
    assert generated_ladder_rungs(bad_pat) == ()
    unsolved_pat = Ladder(
        "UnsolvedPattern",
        (unsolved_step, LadderStep("u1", "U2", (_mono_point((10.0, 0.0, 50.0)),))),
        pattern=RungPattern(first="u0", second="u1", count=3, between_endpoints=True),
    )
    assert generated_ladder_rungs(unsolved_pat) == ()
    assert generated_ladder_rungs(Ladder("NoPattern", (foothold_a,))) == ()


def test_gradients_and_quaternion_speed_edge_cases() -> None:
    assert len(finite_gradient(np.array([]), np.array([]))) == 0
    assert np.isnan(finite_gradient(np.array([1.0]), np.array([0.0]))[0])
    np.testing.assert_allclose(
        finite_gradient(np.array([2.0, 5.0]), np.array([0.0, 0.5])), [6.0, 6.0]
    )
    assert np.all(np.isnan(finite_gradient(np.array([np.nan, 5.0]), np.array([0.0, 0.5]))))
    g_gap = finite_gradient(
        np.array([np.nan, 1.0, 3.0, np.nan, 7.0]),
        np.array([0.0, 1.0, 2.0, 3.0, 4.0]),
    )
    assert np.isnan(g_gap[0]) and np.isnan(g_gap[3]) and np.isnan(g_gap[4])
    assert g_gap[1] == pytest.approx(2.0) and g_gap[2] == pytest.approx(2.0)

    q_empty = np.empty((0, 4), dtype=np.float64)
    assert len(quaternion_angular_speed(q_empty, np.array([]))) == 0
    assert len(enforce_quaternion_hemisphere(q_empty)) == 0
    q1 = np.array([[1.0, 0.0, 0.0, 0.0]])
    assert np.isnan(quaternion_angular_speed(q1, np.array([0.0]))[0])
    q2 = np.array([[1.0, 0.0, 0.0, 0.0], [math.cos(0.1), 0.0, 0.0, math.sin(0.1)]])
    np.testing.assert_allclose(
        quaternion_angular_speed(q2, np.array([0.0, 1.0])), math.degrees(0.2), atol=1e-6
    )
    q2_nan = np.array([[np.nan, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]])
    assert np.all(np.isnan(quaternion_angular_speed(q2_nan, np.array([0.0, 1.0]))))
    q5 = np.array(
        [
            [np.nan, 0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 0.0],
            [math.cos(0.1), 0.0, 0.0, math.sin(0.1)],
            [np.nan, 0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 0.0],
        ]
    )
    s5 = quaternion_angular_speed(q5, np.array([0.0, 1.0, 2.0, 3.0, 4.0]))
    assert np.isnan(s5[0]) and np.isnan(s5[3]) and np.isnan(s5[4])
    assert s5[1] == pytest.approx(math.degrees(0.2))


def test_wheel_variants_and_bar_index_helpers() -> None:
    assert parse_wheel_bar_index("centre") is None
    assert parse_wheel_bar_index("bar_2_right") == 2
    assert parse_wheel_bar_index("bar_bad_left") is None
    assert parse_wheel_bar_index("bar_0_middle") is None
    assert parse_wheel_bar_index("bar_only") is None

    with pytest.raises(ValueError, match="match in length"):
        evaluate_prop_3d(_wheel(), np.array([0, 1]), np.array([0.0]))
    with pytest.raises(ValueError, match="match in length"):
        evaluate_prop_3d(
            _wheel(), np.array([0, 1]), np.array([0.0, 0.1]), reference_frames=np.array([0])
        )

    w_enc = _wheel(with_encoder=True, frame=1)
    ev_enc = evaluate_prop_3d(
        w_enc,
        np.array([0, 1, 2], dtype=np.int64),
        np.array([0.0, 0.1, 0.2], dtype=np.float64),
        selected_features=("axle_left", "axle_right", "bar_0_right"),
        include_derived=False,
        scalar_samples=np.array([np.nan, np.nan, 20.0]),
        scalar_reference=None,
    )
    assert ev_enc.derived == {}
    assert np.all(np.isnan(ev_enc.features_xyz["bar_0_right"][0]))
    assert np.all(np.isfinite(ev_enc.features_xyz["bar_0_right"][1]))
    assert np.all(np.isfinite(ev_enc.features_xyz["bar_0_right"][2]))

    w_static = _wheel(with_encoder=False, frame=5)
    ev_no_bars = evaluate_prop_3d(
        w_static,
        np.array([0, 1], dtype=np.int64),
        np.array([0.0, 0.1], dtype=np.float64),
        selected_features=(),
    )
    assert ev_no_bars.features_xyz == {}
    ev_nan_bars = evaluate_prop_3d(
        w_static,
        np.array([0, 1], dtype=np.int64),
        np.array([0.0, 0.1], dtype=np.float64),
        selected_features=("bar_0_left",),
    )
    assert np.all(np.isnan(ev_nan_bars.features_xyz["bar_0_left"]))
    assert not np.any(wheel_facing_matrix(w_static, CAMERAS["Front"], np.array([np.nan, np.nan])))


def test_belt_visual_and_sensor_edge_branches() -> None:
    frames = np.array([0, 1, 2, 3], dtype=np.int64)
    times = np.array([0.0, 0.1, 0.2, 0.3], dtype=np.float64)
    open_track = BeltTrack(((0.0, 0.0, 50.0), (40.0, 0.0, 50.0)), closed=False)

    static_path_belt = BeltProp("PathStatic", open_track)
    assert "vertex_0" in [s.feature_id for s in prop_features_for(static_path_belt)]
    ev_static = evaluate_prop_3d(static_path_belt, frames, times, selected_features=("vertex_0",))
    assert list(ev_static.features_xyz) == ["vertex_0"] and ev_static.derived == {}

    sensor_open_belt = BeltProp(
        "OpenSensorBelt",
        open_track,
        "mm",
        (1.0, 0.0, 0.0),
        BeltBinding("enc.csv", "d", 0, 0.0, 10.0, 1.0),
    )
    ev_open = evaluate_prop_3d(
        sensor_open_belt,
        frames,
        times,
        selected_features=("vertex_1", "surface_mark"),
        scalar_samples=np.array([0.0, 100.0, np.nan, 5.0]),
        scalar_reference=None,
    )
    assert np.all(np.isfinite(ev_open.features_xyz["surface_mark"][0]))
    assert np.all(np.isnan(ev_open.features_xyz["surface_mark"][1]))
    assert np.all(np.isnan(ev_open.features_xyz["surface_mark"][2]))

    vf0 = BeltVisualFrame(0, _stereo_point((5.0, 0.0, 50.0)))
    vf1_unsolved = BeltVisualFrame(1, _mono_point((15.0, 0.0, 50.0)))
    vf2 = BeltVisualFrame(2, _stereo_point((25.0, 0.0, 50.0)))
    vis_open = BeltProp(
        "VisualOpenBelt",
        open_track,
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=0,
        visual_frames=(vf0, vf1_unsolved, vf2),
    )
    ev_vis = evaluate_prop_3d(vis_open, frames, times, cameras=CAMERAS)
    assert ev_vis.derived["visualopenbelt_travel"][0] == pytest.approx(0.0, abs=1e-3)
    assert np.isnan(ev_vis.derived["visualopenbelt_travel"][1])
    assert ev_vis.derived["visualopenbelt_travel"][2] == pytest.approx(20.0, abs=1e-2)
    assert np.isnan(ev_vis.derived["visualopenbelt_travel"][3])

    closed_track = BeltTrack(((0.0, 0.0, 50.0), (40.0, 0.0, 50.0), (20.0, 30.0, 50.0)), closed=True)
    vis_closed = BeltProp(
        "VisualClosedBelt",
        closed_track,
        "mm",
        (1.0, 0.0, 0.0),
        visual_reference_frame=0,
        visual_frames=(vf0,),
    )
    ev_closed = evaluate_prop_3d(
        vis_closed, np.array([0], dtype=np.int64), np.array([0.0]), cameras=CAMERAS
    )
    assert np.all(np.isfinite(ev_closed.features_xyz["surface_mark"][0]))
    assert np.isnan(ev_closed.derived["visualclosedbelt_travel"][0])

    rollers = side_rollers(100.0, 10.0, 20.0)
    roller_belt = BeltProp(
        "RollerSubset",
        BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True),
        "mm",
        surface_width=20.0,
        surface_normal=(0.0, 1.0, 0.0),
        rollers=rollers,
    )
    ev_rfirst = evaluate_prop_3d(
        roller_belt, np.array([0]), np.array([0.0]), selected_features=("roller_first",)
    )
    assert list(ev_rfirst.features_xyz) == ["roller_first"]
    ev_rsub = evaluate_prop_3d(
        roller_belt, np.array([0]), np.array([0.0]), selected_features=("roller_second",)
    )
    assert list(ev_rsub.features_xyz) == ["roller_second"]


def test_ball_visual_and_sensor_edge_branches() -> None:
    frames = np.array([0, 1, 2, 3], dtype=np.int64)
    times = np.array([0.0, 0.1, 0.2, 0.3], dtype=np.float64)
    surf = BallSurface((0.0, 0.0, 50.0), 30.0)

    ev_static = evaluate_prop_3d(
        BallProp("StaticSphere", surf), frames, times, selected_features=()
    )
    assert ev_static.features_xyz == {}

    sensor_ball = BallProp(
        "SensorBall",
        surf,
        "mm",
        surface_marks=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        binding=BallBinding("imu.csv", ("w", "x", "y", "z"), 0, UnitQuaternion.identity()),
    )
    ev_missing = evaluate_prop_3d(
        sensor_ball, frames, times, selected_features=("mark_0",), quaternion_samples=None
    )
    assert np.all(np.isnan(ev_missing.features_xyz["mark_0"]))

    q_mixed = np.array(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [np.nan, 0.0, 0.0, 0.0],
            [-math.cos(0.2), 0.0, 0.0, -math.sin(0.2)],
        ]
    )
    ev_mixed = evaluate_prop_3d(
        sensor_ball,
        frames,
        times,
        selected_features=("mark_0",),
        quaternion_samples=q_mixed,
        quaternion_reference=None,
    )
    assert np.all(np.isfinite(ev_mixed.features_xyz["mark_0"][0]))
    assert np.all(np.isnan(ev_mixed.features_xyz["mark_0"][1]))

    base_dirs = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    rot = UnitQuaternion.about_axis((0.0, 0.0, 1.0), math.radians(30.0))
    m0 = tuple(_stereo_point(surf.material_point(d, UnitQuaternion.identity())) for d in base_dirs)
    m2 = tuple(_stereo_point(surf.material_point(d, rot)) for d in base_dirs)
    bf0 = BallVisualFrame(0, (m0[0], m0[1], m0[2]))
    bf1_unsolved = BallVisualFrame(
        1,
        (
            _mono_point((30.0, 0.0, 50.0)),
            _mono_point((0.0, 30.0, 50.0)),
            _mono_point((0.0, 0.0, 80.0)),
        ),
    )
    bf2 = BallVisualFrame(2, (m2[0], m2[1], m2[2]))
    vis_ball = BallProp(
        "VisualBall", surf, "mm", visual_reference_frame=0, visual_frames=(bf0, bf1_unsolved, bf2)
    )
    assert "landmark_0" in [s.feature_id for s in prop_features_for(vis_ball)]
    assert np.all(
        np.isnan(evaluate_prop_3d(vis_ball, frames, times, cameras={}).features_xyz["landmark_0"])
    )

    ev_vis = evaluate_prop_3d(
        vis_ball, frames, times, cameras=CAMERAS, selected_features=("landmark_0",)
    )
    assert np.all(np.isfinite(ev_vis.features_xyz["landmark_0"][0]))
    assert np.all(np.isnan(ev_vis.features_xyz["landmark_0"][1]))
    assert np.all(np.isfinite(ev_vis.features_xyz["landmark_0"][2]))
    assert np.all(np.isnan(ev_vis.features_xyz["landmark_0"][3]))

    unsolved_ref = BallProp(
        "UnsolvedRefBall", surf, "mm", visual_reference_frame=1, visual_frames=(bf1_unsolved,)
    )
    ev_uref = evaluate_prop_3d(unsolved_ref, frames, times, cameras=CAMERAS)
    assert np.all(np.isnan(ev_uref.derived["unsolvedrefball_quat_w"]))


def test_projection_and_csv_export_edge_cases(tmp_path: Path) -> None:
    cam = CAMERAS["Front"]
    cam_centre = -cam.rotation_matrix().T @ cam.translation
    behind_pt = cam_centre - 50.0 * cam.rotation_matrix()[2]
    front_pt = np.array([0.0, 0.0, 50.0], dtype=np.float64)

    ev = PropEvaluated3D(
        frame_indices=np.array([0, 1], dtype=np.int64),
        master_times=np.array([0.0, np.nan], dtype=np.float64),
        features_xyz={
            "all_nan": np.full((2, 3), np.nan, dtype=np.float64),
            "behind": np.vstack([behind_pt, np.full(3, np.nan)]),
            "visible": np.vstack([front_pt, np.full(3, np.nan)]),
        },
        derived={"custom_speed": np.array([12.5, np.nan])},
        derived_units={"custom_speed": "cm/s"},
    )
    static_ball = BallProp("Ball", BallSurface((0.0, 0.0, 50.0), 20.0))
    assert project_prop_to_camera(static_ball, None, ev) == {}
    proj = project_prop_to_camera(static_ball, cam, ev)
    assert np.all(np.isnan(proj["all_nan"])) and np.all(np.isnan(proj["behind"]))
    assert proj["visible"][0, 2] == pytest.approx(1.0) and np.all(np.isnan(proj["visible"][1]))

    rollers = side_rollers(100.0, 20.0, 15.0)
    trap_view = BeltSideView(
        camera="Side",
        frame=0,
        pixels=((0.0, 0.0), (100.0, 0.0), (25.0, 50.0), (75.0, 50.0)),
    )
    side_belt = BeltProp(
        "SideTrap",
        BeltTrack(tuple(rollers.point_at(s) for s in rollers.sample_distances()), True),
        "mm",
        surface_width=15.0,
        surface_normal=(0.0, 1.0, 0.0),
        rollers=rollers,
        side_view=trap_view,
    )
    ev_side = PropEvaluated3D(
        frame_indices=np.array([0, 1, 2], dtype=np.int64),
        master_times=np.array([0.0, 0.1, 0.2], dtype=np.float64),
        features_xyz={
            "surface_mark": np.array(
                [[10.0, 5.0, 0.0], [np.nan, np.nan, np.nan], [50.0, -25.0, 0.0]]
            )
        },
        derived={},
        derived_units={},
    )
    proj_side = project_prop_to_camera(side_belt, None, ev_side, camera_name="Side")
    assert np.all(np.isfinite(proj_side["surface_mark"][0]))
    assert np.all(np.isnan(proj_side["surface_mark"][1]))
    assert np.all(np.isnan(proj_side["surface_mark"][2]))

    src_file = tmp_path / "source.csv"
    src_file.write_text("t,v\n0,1\n", encoding="utf-8")
    out_3d = prop_3d_csv_path(tmp_path, "Ball", prop_slug="ball_2")
    assert out_3d.name == "ball_2_prop_3d.csv"
    rep_3d = write_prop_3d_csv(out_3d, ev, sources=(src_file, ""))
    assert rep_3d.rows == 2 and rep_3d.written_rows == 1
    comp_3d = json.loads(companion_path(out_3d).read_text(encoding="utf-8"))
    assert comp_3d["derived_units"] == {"custom_speed": "cm/s"}

    ev_plain = PropEvaluated3D(
        frame_indices=np.array([0], dtype=np.int64),
        master_times=np.array([0.0], dtype=np.float64),
        features_xyz={"visible": np.array([[1.0, 2.0, 3.0]])},
        derived={},
        derived_units={},
    )
    out_plain = prop_3d_csv_path(tmp_path, "Plain")
    write_prop_3d_csv(out_plain, ev_plain)
    assert "derived_channels" not in json.loads(companion_path(out_plain).read_text("utf-8"))

    out_2d = prop_2d_csv_path(
        tmp_path / "DLC_resnet50_cam1.csv", "Ball", camera_stem="cam1", prop_slug="ball_2"
    )
    assert out_2d.name == "cam1_ball_2_prop_2d.csv"
    assert not is_prop_tracking_csv_path(tmp_path / "ordinary.csv")
    proj_nan_lik = {
        "pt": np.array([[12.0, 34.0, np.nan], [np.nan, np.nan, np.nan]], dtype=np.float64)
    }
    rep_2d = write_prop_2d_csv(
        out_2d, np.array([0, 1], dtype=np.int64), proj_nan_lik, sources=(src_file, "")
    )
    assert rep_2d.rows == 2 and rep_2d.written_rows == 1
