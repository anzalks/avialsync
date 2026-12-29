"""Ground-truth unit tests for Phase B physical props, optical kinematics, and interactions."""

from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from avialsync.core.arena_props import (
    ARENA_SHAPES,
    ArenaProp,
    ArenaZone,
    arena_expected_clicks,
    triangulate_arena_clicks,
)
from avialsync.core.belt_rollers import BeltRollers, BeltSideView, side_rollers
from avialsync.core.calibration import CameraModel
from avialsync.core.errors import ExportError, PropModelError
from avialsync.core.optical_prop_kinematics import (
    track_optical_ball,
    track_optical_belt,
    track_optical_wheel,
)
from avialsync.core.physical_props import (
    BallProp,
    BallSurface,
    BeltProp,
    BeltTrack,
    Ladder,
    LadderPoint,
    LadderStep,
    PropStore,
    StepClick,
    UnitQuaternion,
)
from avialsync.core.prop_animal_interactions import compute_prop_animal_interactions
from avialsync.core.prop_context import PropCamera, PropContext
from avialsync.core.prop_feature_catalog import (
    derived_specs_for_prop,
    prop_features_for,
    prop_has_3d_geometry,
)
from avialsync.core.prop_file import (
    PROP_VERSION,
    read_prop_records,
    read_props,
    write_prop,
    write_removed,
)
from avialsync.core.prop_tracking_eval import evaluate_prop_3d, project_prop_to_camera
from avialsync.core.timeline import TimeMap
from avialsync.core.visual_operant_detectors import (
    detect_articulated_state,
    detect_lickspout_bouts,
    detect_roi_led_or_beam,
)
from avialsync.core.wheel import Wheel, WheelFit, WheelGeometry, WheelSpec
from avialsync.engine.optical_prop_worker import (
    OperantDetectionTask,
    OpticalBallTask,
    OpticalBeltTask,
    OpticalPropJobResult,
    OpticalPropWorker,
    OpticalWheelTask,
    PropInteractionTask,
)


def _make_camera(
    name: str = "camA",
    *,
    tx: float = 0.0,
    ty: float = 0.0,
    tz: float = 500.0,
    ry_rad: float = 0.0,
    fx: float = 420.0,
    cx: float = 160.0,
    cy: float = 160.0,
    dist: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0),
) -> CameraModel:
    return CameraModel(
        name=name,
        size=(int(2 * cx), int(2 * cy)),
        matrix=np.array([[fx, 0.0, cx], [0.0, fx, cy], [0.0, 0.0, 1.0]], dtype=np.float64),
        distortions=np.asarray(dist, dtype=np.float64),
        rotation=np.array([0.0, ry_rad, 0.0], dtype=np.float64),
        translation=np.array([tx, ty, tz], dtype=np.float64),
    )


def _quat_rotmat(q: UnitQuaternion) -> np.ndarray:
    w, x, y, z = q.w, q.x, q.y, q.z
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _solved_point(x: float, y: float, z: float) -> LadderPoint:
    return LadderPoint(
        clicks=(StepClick("camA", 0, 10.0, 10.0), StepClick("camB", 0, 20.0, 10.0)),
        xyz=(x, y, z),
        error_px=0.1,
    )


def _make_wheel(
    name: str,
    bar_count: int,
    radius: float,
    half_width: float,
    centre: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> Wheel:
    geom = WheelGeometry(
        centre=centre,
        axle=(0.0, 0.0, 1.0),
        zero=(1.0, 0.0, 0.0),
        radius=radius,
        half_width=half_width,
        bar_count=bar_count,
    )
    fit = WheelFit(
        geometry=geom,
        indices=(),
        residuals=(),
        spacing_deg=(),
        parallel_deg=(),
    )
    return Wheel(
        spec=WheelSpec(name=name, bar_count=bar_count, radius=radius, units="mm"),
        frame=0,
        clicks=(),
        fit=fit,
    )


def _default_points_3d(shape: str) -> tuple[tuple[float, float, float], ...]:
    if shape in ("circular_arena", "barnes", "water_maze"):
        r = 180.0
        return ((r, 0.0, 0.0), (0.0, r, 0.0), (-r, 0.0, 0.0), (0.0, -r, 0.0))
    if shape in ("beam", "rotarod", "operant_lever"):
        return ((0.0, 0.0, 0.0), (300.0, 0.0, 0.0))
    if shape == "pendulum":
        return ((0.0, 0.0, 200.0), (0.0, 0.0, 0.0), (50.0, 0.0, 200.0))
    return ((0.0, 0.0, 0.0), (300.0, 0.0, 0.0), (300.0, 240.0, 0.0), (0.0, 240.0, 0.0))


def test_all_twelve_arena_shapes_zones_and_wireframes_3d_and_1cam() -> None:
    cam_dist = _make_camera(
        "camA", tz=650.0, fx=380.0, cx=240.0, cy=240.0, dist=(-0.14, 0.03, 0.0, 0.0, 0.0)
    )
    assert len(ARENA_SHAPES) == 14
    for shape in ARENA_SHAPES:
        assert arena_expected_clicks(shape) in (2, 4)
        arena_3d = ArenaProp(
            name=f"arena_{shape}",
            shape=shape,
            points_3d=_default_points_3d(shape),
            params=(("wall_height", 40.0),),
            units="mm",
        )
        assert arena_3d.has_3d() is True
        zones = arena_3d.zones()
        assert len(zones) >= 1
        for zone in zones:
            cu, cv = zone.centroid()
            assert math.isfinite(cu) and math.isfinite(cv)
        w3 = arena_3d.wireframe_3d(time_s=0.35)
        w2 = arena_3d.wireframe_2d("camA", camera_model=cam_dist, time_s=0.35)
        assert len(w3) >= 1 and len(w2) >= 1
        pt3 = arena_3d.plane_to_3d(25.0, -15.0, 5.0)
        assert pt3 is not None
        back_uvw = arena_3d.world_to_plane(np.asarray([pt3]))
        assert back_uvw is not None
        np.testing.assert_allclose(back_uvw[0], [25.0, -15.0, 5.0], atol=1e-8)

    plane_3d = ArenaProp(
        "ref_box",
        "open_field_box",
        points_3d=((0.0, 0.0, 0.0), (200.0, 0.0, 0.0), (0.0, 150.0, 0.0)),
    )
    corners_uv = ((0.0, 0.0), (200.0, 0.0), (0.0, 150.0), (200.0, 150.0))
    px_z = [cam_dist.project(np.asarray(plane_3d.plane_to_3d(u, v, 0.0)))[0] for u, v in corners_uv]
    for ordering in ([0, 1, 2, 3], [0, 1, 3, 2]):
        clicks = tuple(StepClick("camA", 0, float(px_z[i][0]), float(px_z[i][1])) for i in ordering)
        box_1c = ArenaProp(
            "box_1c",
            "open_field_box",
            clicks=clicks,
            params=(("width", 200.0), ("length", 150.0)),
            camera="camA",
        )
        assert box_1c.has_3d() is False
        assert box_1c.wireframe_2d("camB", camera_model=cam_dist) == ()
        assert len(box_1c.wireframe_2d("camA", camera_model=cam_dist)) >= 2
        px_mid = box_1c.plane_to_pixel(80.0, 60.0, "camA", camera_model=cam_dist)
        assert px_mid is not None
        uv_back = box_1c.pixels_to_plane(np.asarray([px_mid]), "camA", camera_model=cam_dist)
        assert uv_back is not None
        np.testing.assert_allclose(uv_back[0], [80.0, 60.0], atol=1e-4)

    beam_1c = ArenaProp(
        "beam_1c",
        "beam",
        clicks=(StepClick("camA", 0, 100.0, 200.0), StepClick("camA", 0, 300.0, 200.0)),
        params=(("length", 400.0), ("width", 20.0)),
        camera="camA",
    )
    uv_beam = beam_1c.pixels_to_plane(np.array([[200.0, 205.0]]), "camA")
    assert uv_beam is not None
    np.testing.assert_allclose(uv_beam[0], [200.0, 10.0], atol=1e-6)


def test_triangulate_arena_clicks_and_toml_persistence_roundtrip(tmp_path: Path) -> None:
    cam_a = _make_camera("camA", tx=-90.0, tz=550.0, ry_rad=0.14)
    cam_b = _make_camera("camB", tx=90.0, tz=550.0, ry_rad=-0.14)
    cams = {"camA": cam_a, "camB": cam_b}
    true_pts = ((0.0, 0.0, 10.0), (240.0, 0.0, 10.0), (240.0, 180.0, 10.0), (0.0, 180.0, 10.0))
    groups: list[list[StepClick]] = []
    for pt in true_pts:
        pa = cam_a.project(np.asarray(pt))[0]
        pb = cam_b.project(np.asarray(pt))[0]
        groups.append(
            [
                StepClick("camA", 3, float(pa[0]), float(pa[1])),
                StepClick("camB", 3, float(pb[0]), float(pb[1])),
            ]
        )
    solved = triangulate_arena_clicks(groups, cams)
    assert len(solved) == 4
    np.testing.assert_allclose(np.asarray(solved), np.asarray(true_pts), atol=1e-4)

    arena = ArenaProp(
        name="Morris Pool",
        shape="water_maze",
        clicks=tuple(c for g in groups for c in g),
        points_3d=solved,
        params=(("radius", 600.0), ("platform_u", 180.0), ("platform_v", -120.0)),
        units="mm",
        camera="camA",
        context=PropContext(
            cameras=(PropCamera.capture("srcA", cam_a), PropCamera.capture("srcB", cam_b)),
            reference_camera="camA",
        ),
    )
    store = PropStore()
    store.set("Morris Pool", arena)
    assert store.get("Morris Pool") == arena

    written = write_prop(tmp_path, arena)
    assert written.is_file()
    assert f"version = {PROP_VERSION}" in written.read_text(encoding="utf-8")
    loaded, issues = read_props(tmp_path)
    assert issues == []
    assert len(loaded) == 1
    assert isinstance(loaded[0], ArenaProp)
    assert loaded[0].name == "Morris Pool"
    assert loaded[0].shape == "water_maze"
    assert loaded[0].param("platform_u") == pytest.approx(180.0)
    np.testing.assert_allclose(np.asarray(loaded[0].points_3d), np.asarray(solved), atol=1e-9)

    tomb = write_removed(tmp_path, "Morris Pool", kind="arena")
    assert tomb is not None and tomb.is_file()
    loaded_after, issues_after, tombstones = read_prop_records(tmp_path)
    assert loaded_after == [] and issues_after == [] and tombstones == {"Morris Pool"}


def test_arena_feature_catalog_rotarod_kinematics_and_prop_eval() -> None:
    cam = _make_camera("camA", tz=500.0)
    rod = ArenaProp(
        name="Rod 1",
        shape="rotarod",
        points_3d=((0.0, 0.0, 0.0), (300.0, 0.0, 0.0)),
        params=(("radius", 30.0), ("rpm_0", 6.0), ("accel_rpm_s", 3.0), ("start_time_s", 1.0)),
        units="mm",
    )
    assert prop_has_3d_geometry(rod) is True
    feats = prop_features_for(rod)
    f_ids = {f.feature_id for f in feats}
    assert {"anchor_1", "anchor_2", "zone_rod", "rod_mark"} <= f_ids
    d_specs = derived_specs_for_prop(rod)
    assert [cid for cid, _lbl, _u in d_specs] == ["rod_1_rpm", "rod_1_surface_speed"]
    assert d_specs[1][2] == "mm/s"

    frames = np.arange(4, dtype=np.int64)
    times = np.array([0.5, 1.0, 3.0, 5.0], dtype=np.float64)
    ev3 = evaluate_prop_3d(rod, frames, times, selected_features=[f.feature_id for f in feats])
    np.testing.assert_allclose(ev3.derived["rod_1_rpm"], [6.0, 6.0, 12.0, 18.0], atol=1e-9)
    expected_speed = np.array([6.0, 6.0, 12.0, 18.0]) / 60.0 * (2.0 * math.pi * 30.0)
    np.testing.assert_allclose(ev3.derived["rod_1_surface_speed"], expected_speed, atol=1e-9)
    assert not np.allclose(ev3.features_xyz["rod_mark"][1], ev3.features_xyz["rod_mark"][3])

    px_rod = project_prop_to_camera(rod, cam, ev3, camera_name="camA")
    assert np.all(np.isfinite(px_rod["rod_mark"]))

    box_1c = ArenaProp(
        name="Box1C",
        shape="open_field_box",
        clicks=(
            StepClick("camA", 0, 50.0, 50.0),
            StepClick("camA", 0, 250.0, 50.0),
            StepClick("camA", 0, 50.0, 200.0),
            StepClick("camA", 0, 250.0, 200.0),
        ),
        params=(("width", 400.0), ("length", 300.0)),
        camera="camA",
    )
    assert prop_has_3d_geometry(box_1c) is False
    ev_1c = evaluate_prop_3d(
        box_1c,
        np.array([0, 1], dtype=np.int64),
        np.array([0.0, 1.0]),
        selected_features=["zone_center"],
    )
    px_a = project_prop_to_camera(box_1c, None, ev_1c, camera_name="camA")
    px_b = project_prop_to_camera(box_1c, None, ev_1c, camera_name="camB")
    np.testing.assert_allclose(px_a["zone_center"][0], [150.0, 125.0, 1.0], atol=1e-5)
    assert np.all(np.isnan(px_b["zone_center"]))


def test_arena_validation_rejects_invalid_inputs() -> None:
    with pytest.raises(PropModelError):
        ArenaProp(name="", shape="open_field_box")
    with pytest.raises(PropModelError):
        ArenaProp(name="bad", shape="hex_maze")
    with pytest.raises(PropModelError):
        ArenaProp(name="bad", shape="beam", units="inch")
    with pytest.raises(PropModelError):
        ArenaProp(name="bad", shape="beam", params=(("flag", True),))
    with pytest.raises(PropModelError):
        ArenaZone("z", "Zone", ((0.0, 0.0), (1.0, 0.0)))


def _render_speckled_ball_frames(
    ball: BallProp, cam: CameraModel, omega_vec: np.ndarray, n_frames: int, fps: float
) -> tuple[list[tuple[int, float, np.ndarray]], np.ndarray]:
    w, h = cam.size
    yy, xx = np.mgrid[0:h, 0:w]
    pixels = np.column_stack([xx.ravel().astype(np.float64), yy.ravel().astype(np.float64)])
    norm_xy = cam.normalise(pixels)
    rays_cam = np.column_stack([norm_xy, np.ones(len(pixels), dtype=np.float64)])
    rot_t = cam.rotation_matrix().T
    rays_w = rays_cam @ rot_t.T
    rays_w /= np.linalg.norm(rays_w, axis=1, keepdims=True)
    cam_pos = -rot_t @ cam.translation
    centre = np.asarray(ball.surface.centre, dtype=np.float64)
    rad = float(ball.surface.radius)
    oc = cam_pos - centre
    b_vals = rays_w @ oc
    c_val = float(oc @ oc) - rad * rad
    disc = b_vals * b_vals - c_val
    hit = disc > 0.0
    t_hit = np.where(hit, -b_vals - np.sqrt(np.maximum(0.0, disc)), -1.0)
    hit &= t_hit > 1e-4
    hit_normals = (cam_pos[None, :] + t_hit[hit, None] * rays_w[hit] - centre[None, :]) / rad

    rng = np.random.default_rng(42)
    freqs = rng.uniform(3.5, 11.0, size=(28, 3)) * rng.choice([-1.0, 1.0], size=(28, 3))
    phases = rng.uniform(0.0, 2.0 * math.pi, size=28)
    omega_norm = float(np.linalg.norm(omega_vec))
    ax_arr = omega_vec / omega_norm
    axis = (float(ax_arr[0]), float(ax_arr[1]), float(ax_arr[2]))

    frames: list[tuple[int, float, np.ndarray]] = []
    gt_quats = np.zeros((n_frames, 4), dtype=np.float64)
    for k in range(n_frames):
        t_s = k / fps
        q_gt = UnitQuaternion.about_axis(axis, omega_norm * t_s)
        gt_quats[k] = (q_gt.w, q_gt.x, q_gt.y, q_gt.z)
        # Rotate world hit_normals by q_gt^{-1}: (R^T p)^T = p^T R
        body_pts = hit_normals @ _quat_rotmat(q_gt)
        tex = np.sum(np.sin(body_pts @ freqs.T + phases[None, :]), axis=1)
        vals = 128.0 + 95.0 * np.tanh(0.45 * tex)
        img = np.full(h * w, 30.0, dtype=np.float64)
        img[hit] = vals
        frame_2d = img.reshape(h, w)
        if k in (7, 8):
            frame_2d[45:65, 45:65] = 15.0
        frames.append((k, t_s, frame_2d))
    return frames, gt_quats


def test_optical_ball_recovers_3dof_quaternion_and_angular_velocity() -> None:
    cam = _make_camera("ballCam", tz=210.0, fx=260.0, cx=88.0, cy=88.0)
    ball = BallProp(name="SpeckleBall", surface=BallSurface(centre=(0.0, 0.0, 0.0), radius=55.0))
    omega_true = np.array([0.30, -0.50, 0.25], dtype=np.float64)
    frames, gt_quats = _render_speckled_ball_frames(ball, cam, omega_true, n_frames=16, fps=30.0)
    res = track_optical_ball(frames, ball, cam, template_lock=True)

    assert res.quaternions.shape == (16, 4)
    np.testing.assert_allclose(np.linalg.norm(res.quaternions, axis=1), 1.0, atol=1e-9)
    dots = np.clip(np.abs(np.sum(res.quaternions * gt_quats, axis=1)), 0.0, 1.0)
    angle_errors_deg = np.degrees(2.0 * np.arccos(dots))
    assert float(np.max(angle_errors_deg)) < 3.5
    mean_omega = np.mean(res.omega_rad_s[2:], axis=0)
    np.testing.assert_allclose(mean_omega, omega_true, atol=0.07)


def _belt_texture(s_coord: np.ndarray, period: float) -> np.ndarray:
    ph = 2.0 * math.pi * s_coord / period
    return (
        128.0
        + 55.0 * np.sin(3.0 * ph)
        + 35.0 * np.cos(7.0 * ph + 0.6)
        + 25.0 * np.sin(13.0 * ph - 0.4)
    )


def test_optical_belt_recovers_travel_speed_laps_and_proposals_3d_and_1cam() -> None:
    rollers_sv = side_rollers(centre_distance=160.0, radius=20.0, width=50.0)
    path_len = rollers_sv.length
    speed_true = 180.0
    n_frames, fps = 85, 30.0

    # 1) 1-camera BeltSideView (no 3D calibration required)
    sv = BeltSideView(
        camera="sideCam",
        frame=0,
        pixels=((30.0, 90.0), (190.0, 90.0), (30.0, 70.0), (190.0, 70.0)),
    )
    track_sv = BeltTrack(
        tuple(rollers_sv.point_at(s) for s in rollers_sv.sample_distances()),
        closed=True,
    )
    belt_1c = BeltProp(
        name="SideBelt",
        track=track_sv,
        units="mm",
        surface_width=rollers_sv.width,
        surface_normal=rollers_sv.top_normal,
        travel_direction=(1.0, 0.0, 0.0),
        rollers=rollers_sv,
        side_view=sv,
    )
    yy, xx = np.mgrid[0:140, 0:220]
    s_grid = xx.astype(np.float64) - 30.0
    frames_1c: list[tuple[int, float, np.ndarray]] = []
    for k in range(n_frames):
        t_s = k / fps
        mask = (yy >= 68) & (yy <= 92) & (xx >= 28) & (xx <= 192)
        img = np.where(mask, _belt_texture(s_grid - speed_true * t_s, path_len), 25.0)
        frames_1c.append((k, t_s, img))

    res_1c = track_optical_belt(frames_1c, belt_1c, "sideCam", None, max_proposals=6)
    expected_final = speed_true * ((n_frames - 1) / fps)
    assert res_1c.travel[-1] == pytest.approx(expected_final, rel=0.04)
    assert float(np.median(res_1c.speed[3:-3])) == pytest.approx(speed_true, rel=0.05)
    assert int(res_1c.lap_counts[-1]) >= 1
    assert len(res_1c.proposed_frames) >= 2
    assert belt_1c.visual_frames == ()

    # 2) 3D overhead BeltRollers with calibrated CameraModel and reversed travel_direction
    rollers_3d = BeltRollers(
        first=(0.0, 0.0, 0.0),
        second=(160.0, 0.0, 0.0),
        radius=20.0,
        width=50.0,
        top_normal=(0.0, 0.0, 1.0),
    )
    cam_top = _make_camera("topCam", tx=-80.0, tz=280.0, fx=280.0, cx=120.0, cy=80.0)
    belt_3d = BeltProp(
        name="TopBelt",
        track=BeltTrack(
            tuple(rollers_3d.point_at(s) for s in rollers_3d.sample_distances()),
            closed=True,
        ),
        units="mm",
        surface_width=rollers_3d.width,
        surface_normal=rollers_3d.top_normal,
        travel_direction=(-1.0, 0.0, 0.0),
        rollers=rollers_3d,
    )
    # Top deck lies at z = +20.0 in world -> Z_cam = 20 + 280 = 300.0
    yy3, xx3 = np.mgrid[0:160, 0:240]
    norm3 = cam_top.normalise(
        np.column_stack([xx3.ravel().astype(np.float64), yy3.ravel().astype(np.float64)])
    )
    depth_z = 300.0
    xw = (norm3[:, 0] * depth_z + 80.0).reshape(160, 240)
    yw = (norm3[:, 1] * depth_z).reshape(160, 240)
    on_deck = (xw >= 0.0) & (xw <= 160.0) & (np.abs(yw) <= 25.0)
    frames_3d = [
        (k, k / fps, np.where(on_deck, _belt_texture(xw - (-120.0) * (k / fps), path_len), 20.0))
        for k in range(25)
    ]
    res_3d = track_optical_belt(frames_3d, belt_3d, "topCam", cam_top, max_proposals=5)
    assert res_3d.travel[-1] == pytest.approx(120.0 * (24 / fps), rel=0.05)


def test_optical_wheel_recovers_unwrapped_spoke_turn_and_proposals() -> None:
    cam = _make_camera("wheelCam", tz=260.0, fx=260.0, cx=100.0, cy=100.0)
    wheel = _make_wheel("SpokeWheel", bar_count=12, radius=68.0, half_width=12.0)

    yy, xx = np.mgrid[0:200, 0:200]
    norm = cam.normalise(
        np.column_stack([xx.ravel().astype(np.float64), yy.ravel().astype(np.float64)])
    )
    wx = (norm[:, 0] * 260.0).reshape(200, 200)
    wy = (norm[:, 1] * 260.0).reshape(200, 200)
    rr = np.hypot(wx, wy)
    ang = np.arctan2(wy, wx)

    omega_deg_s = 90.0
    n_frames, fps = 25, 30.0
    frames: list[tuple[int, float, np.ndarray]] = []
    for k in range(n_frames):
        t_s = k / fps
        turn_rad = math.radians(omega_deg_s * t_s)
        spoke_wave = np.exp(18.0 * (np.cos(12.0 * (ang - turn_rad)) - 1.0))
        ring_mask = np.exp(-0.5 * ((rr - 68.0) / 7.5) ** 2)
        illum = 45.0 + 0.15 * wx
        frames.append((k, t_s, illum + 170.0 * ring_mask * spoke_wave))

    res = track_optical_wheel(frames, wheel, "wheelCam", cam, max_proposals=6)
    expected_turn = np.arange(n_frames) * (omega_deg_s / fps)
    np.testing.assert_allclose(res.turn_deg, expected_turn, atol=1.2)
    assert float(np.median(res.angular_velocity_deg_s[2:-2])) == pytest.approx(
        omega_deg_s, rel=0.03
    )
    assert float(np.median(res.snr)) > 2.5
    assert len(res.proposed_observations) >= 3
    assert len(res.proposed_checks) == len(res.proposed_observations)
    assert wheel.binding is None


def test_roi_led_and_beam_modes_reject_global_flicker_and_single_frame_spikes() -> None:
    roi = np.zeros((48, 48), dtype=bool)
    roi[18:28, 18:28] = True
    n_frames, fps = 50, 25.0
    true_active = np.zeros(n_frames, dtype=bool)
    true_active[10:16] = True
    true_active[30:38] = True

    for mode in ("luminance", "red_chroma", "green_chroma", "blue_chroma", "beam_occlusion"):
        frames: list[tuple[int, float, np.ndarray]] = []
        for k in range(n_frames):
            flicker = 80.0 + 35.0 * math.sin(0.35 * k) + (25.0 if k >= 25 else 0.0)
            img = np.full((48, 48, 3), flicker, dtype=np.float64)
            is_on = bool(true_active[k]) or (k == 22)
            if is_on:
                if mode == "luminance":
                    img[roi] += 95.0
                elif mode == "red_chroma":
                    img[roi, 0] += 110.0
                elif mode == "green_chroma":
                    img[roi, 1] += 110.0
                elif mode == "blue_chroma":
                    img[roi, 2] += 110.0
                else:
                    img[roi] -= 65.0
            frames.append((k, k / fps, img))
        res = detect_roi_led_or_beam(frames, roi, mode=mode, min_pulse_frames=2)
        np.testing.assert_array_equal(res.state_ttl > 0.5, true_active)
        np.testing.assert_allclose(res.event_times_s, [10 / fps, 30 / fps], atol=1e-9)


def test_articulated_door_and_lickspout_bout_frequency() -> None:
    roi = np.zeros((32, 32), dtype=bool)
    roi[8:24, 8:24] = True
    yy, xx = np.mgrid[0:32, 0:32]
    closed_t = np.where(xx < 16, 180.0, 40.0)
    open_t = np.where(yy < 16, 180.0, 40.0)
    art_frames = [
        (0, 0.0, closed_t),
        (1, 0.1, closed_t),
        (2, 0.2, 0.5 * closed_t + 0.5 * open_t),
        (3, 0.3, open_t),
        (4, 0.4, open_t),
    ]
    art = detect_articulated_state(art_frames, roi, closed_t, open_t)
    assert art.signal[0] == pytest.approx(0.0, abs=0.05)
    assert art.signal[2] == pytest.approx(0.5, abs=0.1)
    assert art.signal[4] == pytest.approx(1.0, abs=0.05)
    assert art.state_ttl[0] == 0.0 and art.state_ttl[4] == 1.0

    fps = 60.0
    lick_frames: list[tuple[int, float, np.ndarray]] = []
    for k in range(120):
        t_s = k / fps
        img = np.full((24, 24), 40.0, dtype=np.float64)
        if 0.4 <= t_s <= 1.5:
            lick_wave = max(0.0, math.sin(2.0 * math.pi * 8.0 * (t_s - 0.4))) ** 4
            img[8:16, 8:16] += 130.0 * lick_wave
        lick_frames.append((k, t_s, img))
    lick = detect_lickspout_bouts(
        lick_frames, np.pad(np.ones((8, 8), dtype=bool), 8), band_hz=(4.0, 13.0)
    )
    assert len(lick.event_times_s) >= 7
    assert lick.rate_hz is not None
    active_rates = lick.rate_hz[lick.state_ttl > 0.5]
    assert len(active_rates) >= 15
    assert float(np.median(active_rates)) == pytest.approx(8.0, abs=1.0)


def test_3d_and_1cam_arena_zone_occupancy_dwell_entries_gaze_and_bearing() -> None:
    box = ArenaProp(
        name="OpenField",
        shape="open_field_box",
        points_3d=((0.0, 0.0, 0.0), (400.0, 0.0, 0.0), (400.0, 400.0, 0.0), (0.0, 400.0, 0.0)),
        params=(("border_fraction", 0.25),),
        units="mm",
    )
    times = np.arange(10, dtype=np.float64) * 0.5
    # Centroid jitters by 0.15 mm at boundary i=6 (99.85) before exiting cleanly at i=7
    centroid = np.array(
        [
            [40.0, 40.0, 0.0],
            [50.0, 50.0, 0.0],
            [80.0, 80.0, 0.0],
            [180.0, 180.0, 0.0],
            [200.0, 200.0, 0.0],
            [101.0, 200.0, 0.0],
            [99.85, 200.0, 0.0],
            [60.0, 200.0, 0.0],
            [50.0, 200.0, 0.0],
            [180.0, 200.0, 0.0],
        ]
    )
    res_box = compute_prop_animal_interactions(box, times, {"centroid": centroid})
    np.testing.assert_array_equal(
        res_box.channels["in_zone_center"], [0, 0, 0, 1, 1, 1, 1, 0, 0, 1]
    )
    assert res_box.channels["entries_zone_center"][-1] == pytest.approx(2.0)
    assert res_box.channels["dwell_zone_center_s"][-1] == pytest.approx(5 * 0.5)
    assert any("OpenField: Center" in m[2] for m in res_box.proposed_markers)

    obj = ArenaProp(
        name="NovelObj",
        shape="zone_object",
        points_3d=((100.0, 0.0, 0.0), (140.0, 0.0, 0.0)),
        params=(("radius", 10.0), ("interaction_margin", 20.0)),
        units="mm",
    )
    neck = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]], dtype=np.float64)
    # Frame 0 faces +x toward object; Frame 1 faces +y (object is 90 deg right -> -90 deg)
    snout = np.array([[20.0, 0.0, 0.0], [0.0, 20.0, 0.0]], dtype=np.float64)
    res_obj = compute_prop_animal_interactions(
        obj, np.array([0.0, 1.0]), {"neck": neck, "snout": snout}
    )
    np.testing.assert_allclose(
        res_obj.channels["snout_dist_to_novelobj"],
        [70.0, math.hypot(100.0, 20.0) - 10.0],
        atol=1e-6,
    )
    np.testing.assert_array_equal(res_obj.channels["attending_novelobj"], [1.0, 0.0])
    assert res_obj.channels["novelobj_bearing_deg"][0] == pytest.approx(0.0, abs=1e-6)
    assert res_obj.channels["novelobj_bearing_deg"][1] < -70.0

    box_1c = ArenaProp(
        name="Box2D",
        shape="open_field_box",
        clicks=(
            StepClick("camA", 0, 0.0, 0.0),
            StepClick("camA", 0, 200.0, 0.0),
            StepClick("camA", 0, 0.0, 200.0),
            StepClick("camA", 0, 200.0, 200.0),
        ),
        params=(("width", 400.0), ("length", 400.0)),
        camera="camA",
    )
    px_body = np.array([[100.0, 100.0], [10.0, 10.0]], dtype=np.float64)
    res_2d = compute_prop_animal_interactions(box_1c, np.array([0.0, 1.0]), {"body": px_body})
    np.testing.assert_array_equal(res_2d.channels["in_zone_center"], [1.0, 0.0])


def test_ladder_and_beam_foot_slip_detection_tags_irregular_steps() -> None:
    ladder = Ladder(
        name="IrregularLadder",
        steps=(
            LadderStep(
                step_id="s1",
                label="Step 1",
                points=(_solved_point(0.0, -25.0, 0.0), _solved_point(0.0, 25.0, 0.0)),
            ),
            LadderStep(
                step_id="s2",
                label="Step 2",
                points=(_solved_point(50.0, -25.0, 0.0), _solved_point(50.0, 25.0, 0.0)),
                irregular="missing",
            ),
            LadderStep(
                step_id="s3",
                label="Step 3",
                points=(_solved_point(100.0, -25.0, 0.0), _solved_point(100.0, 25.0, 0.0)),
            ),
        ),
        units="mm",
    )
    times = np.arange(7, dtype=np.float64) * 0.05
    left_paw = np.array(
        [
            [45.0, 0.0, 2.0],
            [48.0, 0.0, -1.0],
            [50.0, 0.0, -9.0],
            [51.0, 0.0, -12.0],
            [52.0, 0.0, -4.0],
            [54.0, 0.0, 1.0],
            [56.0, 0.0, 2.0],
        ]
    )
    right_paw = np.tile(np.array([[10.0, 5.0, 2.0]]), (7, 1))
    res = compute_prop_animal_interactions(
        ladder,
        times,
        {"left_hindpaw": left_paw, "right_forepaw": right_paw},
        slip_drop_threshold=5.0,
    )
    assert float(np.nanmax(res.channels["left_hindpaw_slip"])) == 1.0
    assert float(np.nanmax(res.channels["right_forepaw_slip"])) == 0.0
    assert any("left_hindpaw slip near Step 2 [missing]" == m[2] for m in res.proposed_markers)

    beam = ArenaProp(
        "NarrowBeam",
        "beam",
        points_3d=((0.0, 0.0, 0.0), (400.0, 0.0, 0.0)),
        params=(("fault_drop", 6.0),),
    )
    res_beam = compute_prop_animal_interactions(beam, times, {"left_hindpaw": left_paw})
    assert float(np.nanmax(res_beam.channels["left_hindpaw_slip"])) == 1.0


def _write_test_mp4(path: Path, frames_rgb: list[np.ndarray], fps: int = 25) -> Path:
    h, w, _ = frames_rgb[0].shape
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = w
        stream.height = h
        stream.pix_fmt = "yuv420p"
        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        for idx, arr in enumerate(frames_rgb):
            vf = av.VideoFrame.from_ndarray(arr.astype(np.uint8), format="rgb24")
            vf.pts = idx
            vf.time_base = tb
            for packet in stream.encode(vf):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_optical_prop_worker_streams_pyav_mp4_writes_csv_and_cancels(tmp_path: Path) -> None:
    roi = np.zeros((64, 64), dtype=bool)
    roi[20:44, 20:44] = True
    mp4_frames: list[np.ndarray] = []
    for k in range(30):
        arr = np.full((64, 64, 3), 30, dtype=np.uint8)
        if 8 <= k <= 15:
            arr[roi] = 225
        mp4_frames.append(arr)
    mp4_path = _write_test_mp4(tmp_path / "operant_led.mp4", mp4_frames, fps=25)
    csv_out = tmp_path / "operant_ttl.csv"

    task = OperantDetectionTask(
        roi_mask=roi,
        detector="led_or_beam",
        mode="luminance",
        channel_prefix="cue_led",
        camera_id="camA",
        video_path=mp4_path,
        time_map=TimeMap(offset=-100.0),
        output_csv=csv_out,
    )
    outcomes: list[OpticalPropJobResult] = []
    errors: list[Exception] = []
    worker = OpticalPropWorker(task)
    worker.finished.connect(outcomes.append)
    worker.error.connect(errors.append)
    worker.run()

    assert errors == []
    assert len(outcomes) == 1
    out = outcomes[0]
    assert out.kind == "operant" and out.csv_path == csv_out and csv_out.is_file()
    header = csv_out.read_text(encoding="utf-8").splitlines()[0]
    assert "cue_led_ttl" in header and "cue_led_signal" in header
    assert float(out.result.times_s[0]) >= 100.0

    # Interaction task via worker
    box = ArenaProp(
        "BoxW",
        "open_field_box",
        points_3d=((0.0, 0.0, 0.0), (200.0, 0.0, 0.0), (200.0, 200.0, 0.0)),
    )
    int_csv = tmp_path / "interactions.csv"
    int_worker = OpticalPropWorker(
        PropInteractionTask(
            prop=box,
            times_s=np.array([0.0, 0.5, 1.0]),
            bodyparts={
                "centroid": np.array([[100.0, 100.0, 0.0], [100.0, 100.0, 0.0], [10.0, 10.0, 0.0]])
            },
            output_csv=int_csv,
        )
    )
    int_out: list[OpticalPropJobResult] = []
    int_worker.finished.connect(int_out.append)
    int_worker.run()
    assert len(int_out) == 1 and int_csv.is_file()

    # Wheel, belt, and ball tasks via worker
    cam_w = _make_camera("camW", tz=260.0, fx=260.0, cx=90.0, cy=90.0)
    wheel = _make_wheel("W1", bar_count=10, radius=60.0, half_width=10.0)
    blank_frames = [(k, k / 30.0, np.full((180, 180), 80.0)) for k in range(6)]
    belt_w = BeltProp(
        name="B1",
        track=BeltTrack(((0.0, 0.0, 0.0), (100.0, 0.0, 0.0)), closed=False),
        units="mm",
        surface_width=20.0,
        surface_normal=(0.0, 0.0, 1.0),
    )
    for sub_task, csv_name in (
        (
            OpticalWheelTask(
                wheel, "camW", cam_w, frames=blank_frames, output_csv=tmp_path / "w.csv"
            ),
            "w.csv",
        ),
        (
            OpticalBeltTask(
                belt_w, "camW", cam_w, frames=blank_frames, output_csv=tmp_path / "b.csv"
            ),
            "b.csv",
        ),
        (
            OpticalBallTask(
                BallProp("Ball1", BallSurface((0.0, 0.0, 0.0), 45.0)),
                cam_w,
                "camW",
                frames=blank_frames,
                output_csv=tmp_path / "q.csv",
            ),
            "q.csv",
        ),
    ):
        res_k: list[OpticalPropJobResult] = []
        w_k = OpticalPropWorker(sub_task)
        w_k.finished.connect(res_k.append)
        w_k.run()
        assert len(res_k) == 1 and (tmp_path / csv_name).is_file()

    # Cooperative cancellation
    cancel_worker = OpticalPropWorker(task)
    cancel_errs: list[Exception] = []
    cancel_worker.error.connect(cancel_errs.append)
    cancel_worker.cancel()
    cancel_worker.run()
    assert len(cancel_errs) == 1 and isinstance(cancel_errs[0], ExportError)
