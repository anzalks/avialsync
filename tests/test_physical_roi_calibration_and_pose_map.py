"""Ground-truth tests for click-based ROI physical calibration and pose mapping (D-266)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from avialsync.core.arena_props import ArenaProp
from avialsync.core.calibration import CameraModel, triangulate
from avialsync.core.commands import SetROICalibrationCommand
from avialsync.core.document import Document
from avialsync.core.edit_program import build as build_edit_program
from avialsync.core.errors import CalibrationError
from avialsync.core.identity_swaps import SwapEvent, SwapGroup, SwapStore
from avialsync.core.physical_animal_form import (
    PhysicalBodyFormSpec,
    evaluate_physical_mapped_pose,
    infer_body_form_spec,
)
from avialsync.core.physical_pose_export import (
    is_physical_mapped_pose_csv,
    physical_pose_csv_path,
    write_physical_mapped_pose_csv,
)
from avialsync.core.physical_props import BallProp, BallSurface
from avialsync.core.point_edits import PointEditStore, PointKey
from avialsync.core.pyramid import PyramidBuilder, PyramidReader
from avialsync.core.roi_calibration import (
    CalibrationAnchor,
    PhysicalROICalibration,
    build_multi_camera_roi_calibration,
    calibration_from_dict,
    calibration_to_dict,
    fit_arena_3d_alignment,
    fit_camera_from_roi_3d,
    fit_planar_homography,
    fit_scale_2pt,
    map_3d_to_arena,
    map_physical_to_pixels,
    map_pixels_to_physical,
)
from avialsync.core.rois import (
    CircleROI,
    RectROI,
    ROIStore,
    read_roi_calibration,
    read_rois,
    write_rois,
)
from avialsync.core.session import SessionState
from avialsync.core.timeline import TimeMap
from avialsync.engine.changes_export_worker import ChangesExportWorker
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.physical_pose_job import (
    DerivedPhysicalPoseWorker,
    PhysicalMappedPoseJob,
    physical_pose_cache_dir,
)
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from tests.test_document import FakeTarget


def _synthetic_oblique_camera(
    name: str,
    cam_pos: tuple[float, float, float],
    look_at: tuple[float, float, float],
    focal: float = 1100.0,
    size: tuple[int, int] = (1280, 1024),
    distortions: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0),
) -> CameraModel:
    c_pos = np.asarray(cam_pos, dtype=np.float64)
    tgt = np.asarray(look_at, dtype=np.float64)
    fwd = tgt - c_pos
    fwd /= np.linalg.norm(fwd)
    up_hint = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(float(np.dot(fwd, up_hint))) > 0.95:
        up_hint = np.array([0.0, -1.0, 0.0], dtype=np.float64)
    right = np.cross(fwd, up_hint)
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    rot = np.vstack([right, down, fwd])
    tvec = -rot @ c_pos
    k_mat = np.array([[focal, 0.0, 0.5 * size[0]], [0.0, focal, 0.5 * size[1]], [0.0, 0.0, 1.0]])
    return CameraModel(
        name=name,
        size=size,
        matrix=k_mat,
        distortions=np.asarray(distortions, dtype=np.float64),
        rotation=Rotation.from_matrix(rot).as_rotvec(),
        translation=tvec,
    )


def test_scale_2pt_calibration_and_roundtrip() -> None:
    anchors = (
        CalibrationAnchor("a1", "Origin", (120.0, 180.0), (0.0, 0.0, 0.0)),
        CalibrationAnchor("a2", "East", (360.0, 360.0), (300.0, 0.0, 0.0)),
    )
    calib = fit_scale_2pt("cam0", anchors, units="mm")
    assert calib.mode == "scale_2pt"
    assert calib.units == "mm"
    assert calib.scale_origin_axis is not None
    assert math.isclose(calib.scale_origin_axis[4], 1.0, rel_tol=1e-9)

    query_world = np.array(
        [[0.0, 0.0, 0.0], [300.0, 0.0, 0.0], [150.0, 80.0, 0.0], [np.nan, 10.0, 0.0]]
    )
    px = map_physical_to_pixels(calib, query_world)
    assert np.allclose(px[0], [120.0, 180.0], atol=1e-9)
    assert np.allclose(px[1], [360.0, 360.0], atol=1e-9)
    assert np.all(np.isnan(px[3]))

    recovered = map_pixels_to_physical(calib, px, height_z=12.5)
    assert np.allclose(recovered[:3, :2], query_world[:3, :2], atol=1e-9)
    assert np.allclose(recovered[:3, 2], 12.5)
    assert np.all(np.isnan(recovered[3]))

    with pytest.raises(CalibrationError):
        fit_scale_2pt("cam0", (anchors[0], anchors[0]), units="mm")
    with pytest.raises(CalibrationError):
        fit_scale_2pt("cam0", anchors, units="inches")


def test_planar_homography_4_and_6_clicks_with_distortion_and_parallax() -> None:
    cam = _synthetic_oblique_camera(
        "cam_oblique",
        cam_pos=(200.0, -380.0, 520.0),
        look_at=(200.0, 200.0, 0.0),
        focal=1050.0,
        distortions=(-0.16, 0.035, 0.0015, -0.001, 0.0),
    )
    floor_pts = np.array(
        [
            [0.0, 0.0, 0.0],
            [400.0, 0.0, 0.0],
            [400.0, 400.0, 0.0],
            [0.0, 400.0, 0.0],
            [200.0, 0.0, 0.0],
            [200.0, 400.0, 0.0],
        ]
    )
    floor_px = cam.project(floor_pts)
    anchors_6 = tuple(
        CalibrationAnchor(
            f"p{i}", f"P{i}", (float(floor_px[i, 0]), float(floor_px[i, 1])), tuple(floor_pts[i])
        )
        for i in range(6)
    )
    cal_4 = fit_planar_homography("cam_oblique", anchors_6[:4], units="mm", camera_model=cam)
    cal_6 = fit_planar_homography("cam_oblique", anchors_6, units="mm", camera_model=cam)
    assert cal_4.rms_px < 1e-4 and cal_4.rms_units < 1e-3
    assert cal_6.rms_px < 1e-4 and cal_6.rms_units < 1e-3

    # Oblique 1-camera parallax test for elevated bodypart at Z = 35 mm above floor
    elevated_true = np.array([[210.0, 175.0, 35.0], [95.0, 310.0, 35.0]])
    elevated_px = cam.project(elevated_true)
    naive_floor = map_pixels_to_physical(cal_6, elevated_px, height_z=0.0, camera_model=cam)
    parallax_err_mm = float(np.linalg.norm(naive_floor[0, :2] - elevated_true[0, :2]))
    assert parallax_err_mm > 15.0  # Substantial oblique parallax without height compensation

    compensated = map_pixels_to_physical(cal_6, elevated_px, height_z=35.0, camera_model=cam)
    assert np.allclose(compensated, elevated_true, atol=0.05)
    reproj_px = map_physical_to_pixels(cal_6, elevated_true, camera_model=cam)
    assert np.allclose(reproj_px, elevated_px, atol=0.05)

    # Bowtie / self-intersecting order must fail cheirality check
    bowtie = (
        CalibrationAnchor("b0", "0", (100.0, 100.0), (0.0, 0.0, 0.0)),
        CalibrationAnchor("b1", "1", (400.0, 400.0), (300.0, 0.0, 0.0)),
        CalibrationAnchor("b2", "2", (400.0, 100.0), (300.0, 300.0, 0.0)),
        CalibrationAnchor("b3", "3", (100.0, 400.0), (0.0, 300.0, 0.0)),
    )
    with pytest.raises(CalibrationError):
        fit_planar_homography("cam_oblique", bowtie, units="mm")


def test_camera_from_roi_3d_6_and_8_clicks_and_multicam_triangulation() -> None:
    cam_a = _synthetic_oblique_camera(
        "camA", (-260.0, -320.0, 460.0), (200.0, 150.0, 80.0), focal=1150.0
    )
    cam_b = _synthetic_oblique_camera(
        "camB", (680.0, -290.0, 440.0), (200.0, 150.0, 80.0), focal=1080.0
    )
    box_corners = np.array(
        [
            [0.0, 0.0, 0.0],
            [400.0, 0.0, 0.0],
            [400.0, 300.0, 0.0],
            [0.0, 300.0, 0.0],
            [0.0, 0.0, 220.0],
            [400.0, 0.0, 220.0],
            [400.0, 300.0, 220.0],
            [0.0, 300.0, 220.0],
        ]
    )
    px_a, px_b = cam_a.project(box_corners), cam_b.project(box_corners)
    anc_a = tuple(
        CalibrationAnchor(
            f"a{i}", f"C{i}", (float(px_a[i, 0]), float(px_a[i, 1])), tuple(box_corners[i])
        )
        for i in range(6)  # 6-point minimum (4 floor + 2 wall-top)
    )
    anc_b = tuple(
        CalibrationAnchor(
            f"b{i}", f"C{i}", (float(px_b[i, 0]), float(px_b[i, 1])), tuple(box_corners[i])
        )
        for i in range(8)
    )
    fit_a = fit_camera_from_roi_3d("camA", (1280, 1024), anc_a, units="mm")
    fit_b = fit_camera_from_roi_3d("camB", (1280, 1024), anc_b, units="mm")
    assert fit_a.rms_px < 0.25 and fit_a.rms_units < 0.25
    assert fit_b.rms_px < 0.25 and fit_b.rms_units < 0.25

    rig = build_multi_camera_roi_calibration((fit_a, fit_b))
    assert rig.names == ("camA", "camB")
    ca, cb = rig.camera("camA"), rig.camera("camB")
    assert ca is not None and cb is not None

    test_pt = np.array([185.0, 140.0, 65.0])
    ua, ub = cam_a.project(test_pt)[0], cam_b.project(test_pt)[0]
    tri_xyz, reproj_err = triangulate(
        [(ca, (float(ua[0]), float(ua[1]))), (cb, (float(ub[0]), float(ub[1])))]
    )
    assert reproj_err < 0.5
    assert np.allclose(tri_xyz, test_pt, atol=0.5)

    # Coplanar 6-point clicks must raise actionable CalibrationError
    flat_6 = tuple(
        CalibrationAnchor(
            f"f{i}",
            f"F{i}",
            (float(i * 40), float((i % 2) * 80)),
            (float(i * 50), float((i % 2) * 100), 0.0),
        )
        for i in range(6)
    )
    with pytest.raises(CalibrationError):
        fit_camera_from_roi_3d("camA", (1280, 1024), flat_6, units="mm")


def test_arena_3d_alignment_umeyama_se3_and_sim3() -> None:
    target = np.array(
        [
            [0.0, 0.0, 0.0],
            [500.0, 0.0, 0.0],
            [500.0, 400.0, 0.0],
            [0.0, 400.0, 0.0],
            [250.0, 200.0, 120.0],
        ]
    )
    rot_true = Rotation.from_euler("zyx", [37.0, -18.0, 12.0], degrees=True).as_matrix()
    t_true = np.array([-140.0, 95.0, -45.0])
    source_rigid = (target - t_true) @ rot_true  # inverse of rot_true @ src + t_true
    cal_se3 = fit_arena_3d_alignment("pose3d", source_rigid, target, units="mm", fit_scale=False)
    assert cal_se3.rms_units < 1e-9
    assert np.allclose(map_3d_to_arena(cal_se3, source_rigid), target, atol=1e-8)

    source_scaled = source_rigid / 2.5
    cal_sim3 = fit_arena_3d_alignment("pose3d", source_scaled, target, units="mm", fit_scale=True)
    assert cal_sim3.rigid_3d_transform is not None
    assert math.isclose(cal_sim3.rigid_3d_transform[2], 2.5, rel_tol=1e-9)
    assert np.allclose(map_3d_to_arena(cal_sim3, source_scaled), target, atol=1e-8)


def test_roi_store_sidecar_toml_session_and_command_persistence(tmp_path: Path) -> None:
    cam = _synthetic_oblique_camera("cam1", (-200.0, -300.0, 450.0), (200.0, 150.0, 60.0))
    box = np.array(
        [[0, 0, 0], [400, 0, 0], [400, 300, 0], [0, 300, 0], [0, 0, 200], [400, 300, 200]],
        dtype=np.float64,
    )
    px = cam.project(box)
    ancs = tuple(CalibrationAnchor(f"a{i}", f"A{i}", tuple(px[i]), tuple(box[i])) for i in range(6))
    cal_3d = fit_camera_from_roi_3d("cam1", (1280, 1024), ancs, units="cm")
    cal_3d_h = PhysicalROICalibration(
        cal_3d.camera_id,
        cal_3d.mode,
        cal_3d.units,
        cal_3d.anchors,
        cal_3d.rms_px,
        cal_3d.rms_units,
        fitted_camera=cal_3d.fitted_camera,
        part_heights=(("snout", 1.8), ("back", 3.2)),
    )
    assert calibration_from_dict(calibration_to_dict(cal_3d_h)) == cal_3d_h

    video = tmp_path / "cam1.mp4"
    video.write_bytes(b"stub")
    rois = (RectROI("arena_box", "Arena", 50.0, 60.0, 500.0, 400.0, role="arena"),)
    write_rois(video, rois, calibration=cal_3d_h)
    assert read_rois(video) == rois
    loaded_cal = read_roi_calibration(video)
    assert loaded_cal == cal_3d_h

    # Backwards-compatible write_rois without calibration
    write_rois(video, rois)
    assert read_rois(video) == rois
    assert read_roi_calibration(video) is None

    store = ROIStore()
    store.set_camera("cam1", rois)
    store.set_calibration("cam1", cal_3d_h)
    assert store.calibration_for("cam1") == cal_3d_h

    session_file = tmp_path / "trial.avv"
    st = SessionState(rois=store.to_dict(), roi_calibrations=store.calibrations_to_dict())
    st.save(session_file)
    restored = SessionState.load(session_file)
    store2 = ROIStore()
    store2.load(restored.rois)
    store2.load_calibrations(restored.roi_calibrations)
    assert store2.calibration_for("cam1") == cal_3d_h

    # Command bus undo/redo with CameraModel inside PhysicalROICalibration
    target = FakeTarget()
    doc = Document()
    before = target.capture_workspace()
    doc.execute(SetROICalibrationCommand("cam1", before=None, after=cal_3d_h), target)
    assert target.roi_calibrations["cam1"] == cal_3d_h
    assert doc.undo(target) is True
    assert target.capture_workspace() == before


def test_infer_body_form_spec_across_species_and_multianimal() -> None:
    rodent = infer_body_form_spec(
        (
            "snout",
            "neck",
            "back",
            "tail_base",
            "left_ear",
            "right_ear",
            "left_forepaw",
            "right_forepaw",
            "left_hindpaw",
            "right_hindpaw",
        )
    )
    assert rodent.spine_chain == ("snout", "neck", "back", "tail_base")
    assert rodent.head_pair == ("neck", "snout")
    assert rodent.width_pair == ("left_ear", "right_ear")
    assert len(rodent.limb_pairs) == 2

    fish = infer_body_form_spec(
        ("head", "swim_bladder", "tail_3", "tail_1", "tail_2", "eye_left", "eye_right")
    )
    assert fish.spine_chain == ("head", "swim_bladder", "tail_1", "tail_2", "tail_3")
    assert fish.width_pair == ("eye_left", "eye_right")

    fly = infer_body_form_spec(
        ("head", "thorax", "abdomen", "wing_left", "wing_right", "left_leg1", "right_leg1")
    )
    assert fly.spine_chain == ("head", "thorax", "abdomen")
    assert fly.width_pair == ("wing_left", "wing_right")
    assert fly.limb_pairs == (("left_leg1", "right_leg1"),)

    multi = infer_body_form_spec(
        (
            "ind1_nose",
            "ind1_neck",
            "ind1_back",
            "ind1_tail_base",
            "ind1_left_ear",
            "ind1_right_ear",
            "ind2_nose",
        )
    )
    assert multi.spine_chain == ("ind1_nose", "ind1_neck", "ind1_back", "ind1_tail_base")
    assert multi.width_pair == ("ind1_left_ear", "ind1_right_ear")

    single = infer_body_form_spec(("centroid",))
    assert single.spine_chain == ("centroid",)
    assert single.head_pair is None


def test_evaluate_physical_mapped_pose_oblique_speed_morphometry_zones_and_wireframes() -> None:
    cam = _synthetic_oblique_camera(
        "cam0", (200.0, -260.0, 300.0), (200.0, 200.0, 0.0), focal=1000.0
    )
    floor = np.array([[0.0, 0.0, 0.0], [400.0, 0.0, 0.0], [400.0, 400.0, 0.0], [0.0, 400.0, 0.0]])
    f_px = cam.project(floor)
    ancs = tuple(
        CalibrationAnchor(f"c{i}", f"C{i}", tuple(f_px[i]), tuple(floor[i])) for i in range(4)
    )
    calib = fit_planar_homography("cam0", ancs, units="mm", camera_model=cam)

    # Constant physical speed 120 mm/s across oblique depth Y = 60 -> 300 mm (2.0 s @ 25 Hz)
    n = 51
    times = np.linspace(0.0, 2.0, n)
    frames = np.arange(n, dtype=np.int64)
    cy = 60.0 + 120.0 * times  # 120 mm/s along +Y
    cx = np.full(n, 200.0)

    # Straight body (L=100 mm, W=30 mm) on first 40 frames; 60-deg spine bend at end
    back_w = np.column_stack([cx, cy, np.zeros(n)])
    snout_w = np.column_stack([cx, cy + 50.0, np.zeros(n)])
    tail_w = np.column_stack([cx, cy - 50.0, np.zeros(n)])
    # Bend snout 60 deg laterally on last 6 frames (still 50 mm from back!)
    ang_b = math.radians(60.0)
    snout_w[-6:, 0] = cx[-6:] + 50.0 * math.sin(ang_b)
    snout_w[-6:, 1] = cy[-6:] + 50.0 * math.cos(ang_b)

    lear_w = np.column_stack([cx - 15.0, cy + 35.0, np.zeros(n)])
    rear_w = np.column_stack([cx + 15.0, cy + 35.0, np.zeros(n)])
    lpaw_w = np.column_stack([cx - 18.0, cy - 20.0, np.zeros(n)])
    rpaw_w = np.column_stack([cx + 18.0, cy - 20.0, np.zeros(n)])

    raw_2d = {
        "snout": cam.project(snout_w),
        "back": cam.project(back_w),
        "tail_base": cam.project(tail_w),
        "left_ear": cam.project(lear_w),
        "right_ear": cam.project(rear_w),
        "left_hindpaw": cam.project(lpaw_w),
        "right_hindpaw": cam.project(rpaw_w),
    }
    # Raw pixel speed changes > 2x across depth due to oblique perspective
    px_dy = np.diff(raw_2d["back"][:, 1]) / np.diff(times)
    assert float(np.max(np.abs(px_dy)) / np.min(np.abs(px_dy))) > 1.8

    arena = ArenaProp(
        "box",
        "open_field_box",
        params=(("width", 400.0), ("length", 400.0), ("border_fraction", 0.25)),
        units="mm",
    )
    reward_px = cam.project(np.array([[200.0, 200.0, 0.0], [235.0, 200.0, 0.0]]))
    r_px = float(np.linalg.norm(reward_px[1] - reward_px[0]))
    operant_roi = CircleROI(
        "rew", "reward_port", float(reward_px[0, 0]), float(reward_px[0, 1]), r_px, role="operant"
    )
    ball = BallProp("novel_ball", BallSurface((200.0, 300.0, 20.0), 20.0), units="mm")

    res = evaluate_physical_mapped_pose(
        frames,
        times,
        raw_2d,
        calibration=calib,
        arena=arena,
        rois=(operant_roi,),
        props=(ball,),
        camera_model=cam,
    )
    assert res.units == "mm"
    # Perspective-corrected speed is constant 120.0 mm/s on straight segment!
    assert np.allclose(res.part_speeds["back"][2:38], 120.0, atol=0.5)
    assert np.allclose(res.form_channels["animal_speed"][2:38], 120.0, atol=0.5)

    # Body morphometry
    assert np.allclose(res.form_channels["body_length"], 100.0, atol=1e-4)
    assert np.allclose(res.form_channels["elongation_ratio"][:40], 1.0, atol=1e-5)
    assert np.allclose(res.form_channels["spine_bend_deg"][:40], 0.0, atol=1e-4)
    assert np.allclose(res.form_channels["spine_bend_deg"][-5:], 60.0, atol=1e-3)
    assert float(res.form_channels["elongation_ratio"][-1]) < 0.90
    assert np.allclose(res.form_channels["body_width"], 30.0, atol=1e-4)
    assert np.allclose(
        res.form_channels["body_form_area"], 0.25 * math.pi * 100.0 * 30.0, atol=1e-3
    )
    assert np.allclose(res.form_channels["stance_width_hindpaw"], 36.0, atol=1e-4)

    # Spatial zones & prop distance
    mid_idx = int(np.argmin(np.abs(cy - 200.0)))
    assert res.form_channels["in_zone_center"][mid_idx] == 1.0
    assert res.form_channels["in_zone_reward_port"][mid_idx] == 1.0
    # Nested smaller reward_port zone wins active_zone_id over larger center zone
    rew_id = res.zone_names.index("reward_port") + 1
    assert res.form_channels["active_zone_id"][mid_idx] == float(rew_id)
    assert res.form_channels["dist_to_arena_wall"][mid_idx] > 180.0
    assert float(res.form_channels["dist_to_novel_ball"][-1]) < 15.0

    # 3D and 2D wireframes
    w3 = res.form_wireframe_3d(mid_idx)
    assert any(solid for _, solid in w3) and any(not solid for _, solid in w3)
    w2 = res.form_wireframe_2d(mid_idx, calib=calib, camera_model=cam)
    assert len(w2) >= 3


def test_physical_pose_export_edit_program_worker_pyramid_and_eks_reimport(tmp_path: Path) -> None:
    cache_dir = tmp_path / "pose_cache"
    cache_dir.mkdir()
    n = 20
    t_src = np.arange(n, dtype=np.float64) / 20.0  # 20 Hz
    # Raw tracker swaps ind1 and ind2 at frame 10!
    # True ind1 sits at px=(200, 100), true ind2 sits at px=(300, 100)
    ind1_x = np.where(np.arange(n) < 10, 200.0, 300.0)
    ind1_y = np.full(n, 100.0)
    ind2_x = np.where(np.arange(n) < 10, 300.0, 200.0)
    ind2_y = np.full(n, 100.0)
    tail_x = np.where(np.arange(n) < 10, 200.0, 300.0)
    tail_y = np.full(n, 140.0)
    tail2_x = np.where(np.arange(n) < 10, 300.0, 200.0)
    tail2_y = np.full(n, 140.0)

    cols = {
        "ind1_nose_x": ind1_x,
        "ind1_nose_y": ind1_y,
        "ind1_tail_base_x": tail_x,
        "ind1_tail_base_y": tail_y,
        "ind2_nose_x": ind2_x,
        "ind2_nose_y": ind2_y,
        "ind2_tail_base_x": tail2_x,
        "ind2_tail_base_y": tail2_y,
    }
    refs: dict[str, ReaderReference] = {}
    tmap = TimeMap(offset=0.0, drift_ms_per_hour=0.0)
    for ch, vals in cols.items():
        PyramidBuilder(cache_dir, ch).build_and_save(t_src, vals)
        refs[ch] = ReaderReference(
            cache_dir, ch, source_id=str(tmp_path / "pose.csv"), time_map=tmap
        )

    group = SwapGroup(
        name="animals",
        lanes=("ind1", "ind2"),
        parts=("nose", "tail_base"),
        members=(
            ("ind1", "nose", "ind1_nose"),
            ("ind1", "tail_base", "ind1_tail_base"),
            ("ind2", "nose", "ind2_nose"),
            ("ind2", "tail_base", "ind2_tail_base"),
        ),
    )
    swap = SwapEvent(index=10, group="animals", lanes=("ind1", "ind2"))
    source_csv = tmp_path / "dlc_pose.csv"
    source_csv.write_text("stub\n", encoding="utf-8")
    swap_store = SwapStore()
    swap_store.set_groups(str(source_csv), (group,))
    swap_store.add(str(source_csv), swap)
    point_store = PointEditStore()
    point_store.set(PointKey(str(source_csv), "ind1_nose", 5), (250.0, 100.0))
    program = build_edit_program(
        str(source_csv),
        swap_store,
        point_store,
        points=("ind1_nose", "ind1_tail_base", "ind2_nose", "ind2_tail_base"),
    )

    calib = fit_scale_2pt(
        "cam0",
        (
            CalibrationAnchor("a0", "O", (100.0, 100.0), (0.0, 0.0, 0.0)),
            CalibrationAnchor("a1", "X", (300.0, 100.0), (20.0, 0.0, 0.0)),  # 0.1 cm/px
        ),
        units="cm",
    )
    out_csv = physical_pose_csv_path(source_csv)
    axes = {
        "ind1_nose": (refs["ind1_nose_x"], refs["ind1_nose_y"]),
        "ind1_tail_base": (refs["ind1_tail_base_x"], refs["ind1_tail_base_y"]),
        "ind2_nose": (refs["ind2_nose_x"], refs["ind2_nose_y"]),
        "ind2_tail_base": (refs["ind2_tail_base_x"], refs["ind2_tail_base_y"]),
    }
    job = PhysicalMappedPoseJob(
        target=out_csv,
        source=source_csv,
        axes=axes,
        time_axis=refs["ind1_nose_x"],
        edit_program=program,
        frame_times=None,
        time_map=tmap,
        calibration=calib,
        arena=None,
        rois=(RectROI("z1", "arena_box", 100.0, 80.0, 250.0, 100.0, role="arena"),),
        props=(),
        form_spec=PhysicalBodyFormSpec(spine_chain=("ind1_nose", "ind1_tail_base")),
        camera_model=None,
        selected_parts=("ind1_nose", "ind1_tail_base"),
    )

    # 1. Execute through ChangesExportWorker
    export_worker = ChangesExportWorker([job])
    summary = export_worker._run_one(job)
    assert out_csv.name in summary
    assert is_physical_mapped_pose_csv(out_csv)

    # 2. Build live PlotPane pyramid channels via DerivedPhysicalPoseWorker
    derived_dir = tmp_path / "derived_pyramid"
    got: list[tuple[str, str, list[str], dict[str, str]]] = []
    errs: list[str] = []
    p_worker = DerivedPhysicalPoseWorker(str(source_csv), derived_dir, job)
    p_worker.finished.connect(lambda sid, cdir, chs, uns: got.append((sid, cdir, chs, uns)))
    p_worker.error.connect(errs.append)
    p_worker.run()
    assert not errs and len(got) == 1
    _sid, cdir_str, built_chs, built_units = got[0]
    assert "ind1_nose_x" in built_chs and "body_length" in built_chs
    assert built_units["ind1_nose_x"] == "cm" and built_units["ind1_nose_speed"] == "cm/s"
    pyr = PyramidReader(Path(cdir_str), "ind1_nose_x")
    try:
        pv = pyr.mapped_columns()[1]
        # Frame 5 has Fix Tracker override px=250 -> (250-100)*0.1 = 15.0 cm!
        assert math.isclose(float(pv[5]), 15.0, abs_tol=1e-6)
        # Frame 15 had raw swap to px=300, repaired by Fix Identities back to px=200 -> 10.0 cm!
        assert math.isclose(float(pv[15]), 10.0, abs_tol=1e-6)
    finally:
        pyr.close()

    # Check cache_root helper path convention
    auto_dir = physical_pose_cache_dir(source_csv)
    assert auto_dir.parent.name == "sources" and auto_dir.name.startswith("physical-pose-")

    # 3. Seamless AOLEksLoader re-import with exact physical units
    assert AOLEksLoader.can_open(out_csv) >= 0.85
    loader = AOLEksLoader()
    loader.open(out_csv, {"fps": 20.0})
    ch_map = {ci.name: ci.unit for ci in loader.channels()}
    assert ch_map["ind1_nose_x"] == "cm"
    assert ch_map["center_of_mass_x"] == "cm"
    assert ch_map["ind1_nose_speed"] == "cm/s"
    assert ch_map["animal_speed"] == "cm/s"
    assert ch_map["animal_accel"] == "cm/s^2"
    assert ch_map["body_length"] == "cm"
    assert ch_map["body_form_area"] == "cm^2"
    assert ch_map["heading_arena_deg"] == "deg"
    assert ch_map["active_zone_id"] == ""
    assert ch_map["in_zone_arena_box"] == ""
    assert ch_map["dist_to_arena_wall"] == "cm"

    chunks = list(loader.read_all_chunks(tuple(ch_map)))
    assert len(chunks) >= 1
    reimported_x = chunks[0]["ind1_nose_x"][1]
    assert math.isclose(float(reimported_x[5]), 15.0, abs_tol=1e-5)
    assert math.isclose(float(reimported_x[15]), 10.0, abs_tol=1e-5)
    reimported_bl = chunks[0]["body_length"][1]
    assert np.allclose(reimported_bl[:4], 4.0, atol=1e-5)  # 40 px * 0.1 cm/px = 4.0 cm

    # Verify standalone write_physical_mapped_pose_csv with custom non-suffix filename still detects
    custom_csv = tmp_path / "custom_mapped_table.csv"
    res_small = evaluate_physical_mapped_pose(
        np.array([0, 1], dtype=np.int64),
        np.array([0.0, 0.5]),
        {"nose": np.array([[100.0, 100.0], [200.0, 100.0]])},
        calibration=calib,
    )
    written = write_physical_mapped_pose_csv(custom_csv, res_small, sources=(source_csv,))
    assert written == custom_csv
    assert is_physical_mapped_pose_csv(custom_csv)
