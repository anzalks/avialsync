"""Ground-truth synthetic video tests for built-in ClassicalParticleTrackerPlugin."""

from __future__ import annotations

import ast
import math
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import polars as pl

from avialsync.analyzers.particle_tracker import (
    ClassicalParticleTrackerPlugin,
    de_cabling,
    segmentation,
)
from avialsync.core.analyzer_api import AnalyzerContext, AnalyzerResult, CameraAnalyzerInput
from avialsync.core.artifact_provenance import companion_path
from avialsync.core.calibration import Calibration, CameraModel
from avialsync.core.identity_detect import Trajectory
from avialsync.core.identity_detect import detect as detect_identity_swaps
from avialsync.core.plugin_check import list_plugins
from avialsync.core.registry import LoaderRegistry
from avialsync.core.rois import ROISpec, WellGridROI
from avialsync.core.timeline import TimeMap
from avialsync.loaders.aol_eks_loader import AOLEksLoader
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.tracking_loader import TrackingLoader

REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = REPO_ROOT / "src" / "avialsync" / "analyzers" / "particle_tracker"
EXAMPLE_SRC_DIR = REPO_ROOT / "examples" / "plugins" / "avialsync-plugin-particle-tracker" / "src"


def _encode_rgb_video(path: Path, frames: list[np.ndarray], fps: int = 30) -> Path:
    h, w, _ = frames[0].shape
    actual = path.with_suffix(".mkv") if path.suffix != ".mkv" else path
    container = av.open(str(actual), mode="w")
    try:
        stream = container.add_stream("ffv1", rate=fps)
        stream.width, stream.height, stream.pix_fmt = w, h, "bgr0"
        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        for idx, rgb in enumerate(frames):
            vf = av.VideoFrame.from_ndarray(np.asarray(rgb, dtype=np.uint8), format="rgb24")
            vf.pts = idx
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    finally:
        container.close()
    return actual


def _encode_gray12_video(path: Path, frames_u16: list[np.ndarray], fps: int = 30) -> Path:
    h, w = frames_u16[0].shape
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("ffv1", rate=fps)
        stream.width, stream.height, stream.pix_fmt = w, h, "gray12le"
        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        for idx, plane in enumerate(frames_u16):
            vf = av.VideoFrame.from_ndarray(np.clip(plane, 0, 4095).astype(np.uint16), "gray12le")
            vf.pts = idx
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    finally:
        container.close()
    return path


def _draw_ellipse(
    img: np.ndarray, cx: float, cy: float, a: float, b: float, ang: float, color: tuple[int, ...]
) -> None:
    yy, xx = np.ogrid[: img.shape[0], : img.shape[1]]
    dx, dy = xx - cx, yy - cy
    ca, sa = math.cos(ang), math.sin(ang)
    u, v = dx * ca + dy * sa, -dx * sa + dy * ca
    mask = (u / max(a, 0.5)) ** 2 + (v / max(b, 0.5)) ** 2 <= 1.0
    img[mask] = color if img.ndim == 3 else color[0]


def _draw_segment(
    img: np.ndarray, p0: tuple[float, float], p1: tuple[float, float], radius: float, val: int
) -> None:
    yy, xx = np.ogrid[: img.shape[0], : img.shape[1]]
    vx, vy = p1[0] - p0[0], p1[1] - p0[1]
    t = np.clip(((xx - p0[0]) * vx + (yy - p0[1]) * vy) / max(1e-6, vx * vx + vy * vy), 0.0, 1.0)
    img[(xx - (p0[0] + t * vx)) ** 2 + (yy - (p0[1] + t * vy)) ** 2 <= radius * radius] = val


def _cam_input(
    cid: str,
    path: Path,
    n_frames: int,
    fps: int = 30,
    *,
    rois: tuple[ROISpec, ...] = (),
    camera_model: CameraModel | None = None,
) -> CameraAnalyzerInput:
    ft = np.arange(n_frames, dtype=np.float64) / float(fps)
    return CameraAnalyzerInput(cid, cid, path, ft, TimeMap(), rois=rois, camera_model=camera_model)


def _open_tracking(path: Path, fps: float = 30.0) -> TrackingLoader:
    loader = TrackingLoader()
    assert loader.can_open(path) == 1.0
    loader.open(path, {"fps": fps})
    return loader


def _read_col(loader: TrackingLoader, channel: str) -> np.ndarray:
    chunks = list(loader.read_chunks(channel))
    return np.concatenate([vals for _t, vals in chunks]) if chunks else np.empty(0)


def _run_plugin(
    cameras: tuple[CameraAnalyzerInput, ...],
    settings: dict[str, object],
    *,
    out_dir: Path,
    calibration: Calibration | None = None,
    ab_range: tuple[float, float] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> AnalyzerResult:
    ctx = AnalyzerContext(
        cameras=cameras,
        calibration=calibration,
        ab_range=ab_range,
        output_dir=out_dir,
        settings=settings,
    )
    is_cancelled = cancel or (lambda: False)
    return ClassicalParticleTrackerPlugin().analyze(ctx, lambda _p, _m: None, is_cancelled)


def test_plugin_discovery_plugin_check_and_headless_purity(tmp_path: Path) -> None:
    banned = {"cv2", "PySide6", "PyQt5", "PyQt6"}
    for py_file in [*sorted(PKG_DIR.glob("*.py")), *sorted(EXAMPLE_SRC_DIR.rglob("*.py"))]:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not ({alias.name.split(".")[0] for alias in node.names} & banned)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in banned
    builtin_reg = LoaderRegistry(plugin_dirs=[])
    assert (
        builtin_reg.plugin_errors == []
        and ClassicalParticleTrackerPlugin in builtin_reg.analyzers()
    )
    report = list_plugins(builtin_reg)
    assert report.ok and "analyzer: Classical Particle & Arena Tracker (built in)" in report.lines
    default_reg = LoaderRegistry()
    assert default_reg.plugin_errors == []
    assert sum(c.plugin_id() == "particle_tracker" for c in default_reg.analyzers()) == 1
    ex_reg = LoaderRegistry(plugin_dirs=[EXAMPLE_SRC_DIR])
    assert ex_reg.plugin_errors == []
    ex_cls = next(c for c in ex_reg.analyzers() if c.plugin_id() == "example_particle")
    ex_img = np.zeros((32, 32, 3), dtype=np.uint8)
    _draw_ellipse(ex_img, 18.0, 14.0, 4.0, 4.0, 0.0, (240, 240, 240))
    ex_vid = _encode_rgb_video(tmp_path / "ex.mkv", [ex_img, ex_img], fps=30)
    ex_ctx = AnalyzerContext(cameras=(_cam_input("c0", ex_vid, 2),), output_dir=tmp_path)
    ex_res = ex_cls().analyze(ex_ctx, lambda _p, _m: None, lambda: False)
    assert len(ex_res.artifacts) == 1 and _open_tracking(ex_res.artifacts[0].path).pose_schema()

    bg = segmentation.RunningBackground(np.full((24, 24), 100.0, dtype=np.float32), alpha=0.5)
    mask = np.zeros((24, 24), dtype=bool)
    mask[8:16, 8:16] = True
    frame = np.full((24, 24), 140.0, dtype=np.float32)
    frame[mask] = 10.0
    updated = bg.update(frame, mask)
    assert float(updated[12, 12]) == 100.0 and float(updated[2, 2]) == 120.0
    assert segmentation.mad_threshold(updated) > 95.0
    assert segmentation.adaptive_threshold_mask(140.0 - frame, window=9, offset=10.0)[12, 12]


def test_walking_flies_crossing_gmm_split_and_ab_window_parity(tmp_path: Path) -> None:
    n_f, fps = 24, 30
    frames: list[np.ndarray] = []
    gt1, gt2 = np.zeros((n_f, 2)), np.zeros((n_f, 2))
    for k in range(n_f):
        img = np.full((120, 160, 3), 230, dtype=np.uint8)
        u = k / float(n_f - 1)
        p1, p2 = (30.0 + 100.0 * u, 34.0 + 52.0 * u), (30.0 + 100.0 * u, 86.0 - 52.0 * u)
        gt1[k], gt2[k] = p1, p2
        for px, py, ang in ((p1[0], p1[1], 0.45), (p2[0], p2[1], -0.45)):
            _draw_ellipse(
                img, px - 4.0 * math.cos(ang), py - 4.0 * math.sin(ang), 6.0, 4.0, ang, (150,) * 3
            )
            _draw_ellipse(img, px, py, 5.5, 2.8, ang, (35, 35, 35))
        frames.append(img)
    vid = _encode_rgb_video(tmp_path / "flies_cross.mkv", frames, fps=fps)
    cam = _cam_input("cam_fly", vid, n_f, fps)
    res = _run_plugin((cam,), {"preset": "flies_walking", "max_animals": 2}, out_dir=tmp_path)
    pose_art = next(a for a in res.artifacts if a.kind == "pose2d")
    assert companion_path(pose_art.path).exists()

    loader = _open_tracking(pose_art.path, fps=fps)
    schema = loader.pose_schema()
    assert schema is not None and {pt.individual for pt in schema.points} == {"ind1", "ind2"}
    c1 = np.column_stack(
        [_read_col(loader, "ind1_centroid_x"), _read_col(loader, "ind1_centroid_y")]
    )
    c2 = np.column_stack(
        [_read_col(loader, "ind2_centroid_x"), _read_col(loader, "ind2_centroid_y")]
    )
    d_min = np.minimum(np.linalg.norm(c1 - gt1, axis=1), np.linalg.norm(c2 - gt1, axis=1))
    assert float(np.sqrt(np.mean(d_min**2))) < 4.5
    _ = detect_identity_swaps(
        {"ind1": Trajectory(c1[:, 0], c1[:, 1]), "ind2": Trajectory(c2[:, 0], c2[:, 1])}
    )
    ab_dir = tmp_path / "ab_sub"
    res_ab = _run_plugin(
        (cam,), {"preset": "flies_walking", "max_animals": 1}, out_dir=ab_dir, ab_range=(0.2, 0.5)
    )
    ab_x = _read_col(_open_tracking(res_ab.artifacts[0].path, fps=fps), "centroid_x")
    assert len(ab_x) == n_f and np.isnan(ab_x[0]) and np.isnan(ab_x[-1]) and np.isfinite(ab_x[9])
    assert _run_plugin((cam,), {}, out_dir=ab_dir, cancel=lambda: True).artifacts == ()


def test_tethered_fly_flight_wba_asymmetry_and_frequency(tmp_path: Path) -> None:
    n_f, fps = 30, 60
    frames: list[np.ndarray] = []
    for k in range(n_f):
        img = np.full((128, 128, 3), 15, dtype=np.uint8)
        t_s = k / float(fps)
        amp_l = 68.0 + 8.0 * math.sin(2.0 * math.pi * 6.0 * t_s)
        amp_r = 42.0 + 8.0 * math.sin(2.0 * math.pi * 6.0 * t_s)
        yy, xx = np.ogrid[:128, :128]
        dx, dy = xx - 64.0, yy - 64.0
        rad = np.hypot(dx, dy)
        ang = (np.degrees(np.arctan2(dy, dx) + 0.5 * math.pi) + 180.0) % 360.0 - 180.0
        in_ring = (rad >= 12.0) & (rad <= 46.0)
        img[in_ring & (ang <= -12.0) & (ang >= -amp_l)] = (210, 210, 210)
        img[in_ring & (ang >= 12.0) & (ang <= amp_r)] = (210, 210, 210)
        _draw_ellipse(img, 64.0, 64.0, 8.0, 5.0, 0.5 * math.pi, (240, 240, 240))
        frames.append(img)
    vid = _encode_rgb_video(tmp_path / "fly_wba.mkv", frames, fps=fps)
    cam = _cam_input("cam_wba", vid, n_f, fps)
    res = _run_plugin(
        (cam,), {"preset": "flies_tethered_wba", "polarity": "light_on_dark"}, out_dir=tmp_path
    )
    ts_art = next(a for a in res.artifacts if a.kind == "timeseries")
    csv_src = CSVLoader()
    csv_src.open(ts_art.path, {})
    assert len(csv_src.channels()) >= 4
    df = pl.read_csv(ts_art.path, comment_prefix="#")
    wl_m = float(np.mean(df["wba_left_deg"].to_numpy()))
    wr_m = float(np.mean(df["wba_right_deg"].to_numpy()))
    dw_m = float(np.mean(df["delta_wba_deg"].to_numpy()))
    hz_m = float(np.mean(df["stroke_freq_hz"].to_numpy()))
    assert wl_m > wr_m + 14.0 and dw_m > 14.0 and hz_m > 2.5


def test_zebrafish_tail_skeleton_bouts_and_vergence(tmp_path: Path) -> None:
    n_f, fps = 24, 40
    frames: list[np.ndarray] = []
    gt_head = np.zeros((n_f, 2))
    for k in range(n_f):
        img = np.full((120, 160, 3), 235, dtype=np.uint8)
        hx, hy = (45.0 if k < 10 else 45.0 + 4.5 * (k - 9)), 60.0
        gt_head[k] = (hx, hy)
        _draw_ellipse(img, hx, hy, 4.0, 2.6, 0.0, (70, 70, 70))
        _draw_ellipse(img, hx + 3.5, hy - 4.5, 3.0, 1.4, 0.42, (10, 10, 10))
        _draw_ellipse(img, hx + 3.5, hy + 4.5, 3.0, 1.4, -0.42, (10, 10, 10))
        bend = 0.0 if k < 10 else 0.09 * math.sin(1.1 * (k - 9))
        px, py, ang = hx, hy, math.pi
        for _s in range(10):
            ang += bend
            nx, ny = px + 3.5 * math.cos(ang), py + 3.5 * math.sin(ang)
            _draw_segment(img[:, :, 0], (px, py), (nx, ny), 1.6, 55)
            img[:, :, 1] = img[:, :, 2] = img[:, :, 0]
            px, py = nx, ny
        frames.append(img)
    vid = _encode_rgb_video(tmp_path / "larva.mkv", frames, fps=fps)
    cam = _cam_input("cam_zf", vid, n_f, fps)
    res = _run_plugin((cam,), {"preset": "zebrafish_larval", "tail_segments": 10}, out_dir=tmp_path)
    pose_art = next(a for a in res.artifacts if a.kind == "pose2d")
    ts_art = next(a for a in res.artifacts if a.kind == "timeseries")
    assert ts_art.trigger_channels == {"bout_events": "sparse_events"}
    zf_loader = _open_tracking(pose_art.path, fps=fps)
    hx_tr, hy_tr = _read_col(zf_loader, "head_x"), _read_col(zf_loader, "head_y")
    assert (
        float(np.sqrt(np.mean((hx_tr - gt_head[:, 0]) ** 2 + (hy_tr - gt_head[:, 1]) ** 2))) < 3.5
    )
    assert np.all(np.isfinite(_read_col(zf_loader, "tail_10_x")))
    df = pl.read_csv(ts_art.path, comment_prefix="#")
    assert float(np.max(np.abs(df["tail_tip_angle_deg"].to_numpy()[11:]))) > 15.0
    assert float(np.max(df["bout_events"].to_numpy()[10:])) == 1.0
    assert float(np.max(df["vergence_deg"].to_numpy())) > 10.0


def test_zebrafish_multi_well_grid_batch_tracking(tmp_path: Path) -> None:
    grid = WellGridROI(
        roi_id="plate4",
        label="2x2",
        rows=2,
        cols=2,
        corners=((8.0, 8.0), (152.0, 8.0), (152.0, 152.0), (8.0, 152.0)),
        well_radius_fraction=0.38,
    )
    w_frames: list[np.ndarray] = []
    centers = [(44.0, 44.0), (116.0, 44.0), (44.0, 116.0), (116.0, 116.0)]
    for k in range(14):
        w_img = np.full((160, 160, 3), 230, dtype=np.uint8)
        for wi, (cx, cy) in enumerate(centers):
            th = 0.35 * k + wi
            _draw_ellipse(
                w_img, cx + 10.0 * math.cos(th), cy + 10.0 * math.sin(th), 3.5, 2.5, th, (30,) * 3
            )
        w_frames.append(w_img)
    w_vid = _encode_rgb_video(tmp_path / "wells.mkv", w_frames, fps=30)
    w_cam = _cam_input("cam_wells", w_vid, 14, 30, rois=(grid,))
    w_res = _run_plugin((w_cam,), {"preset": "zebrafish_larval"}, out_dir=tmp_path)
    w_schema = _open_tracking(w_res.artifacts[0].path, fps=30).pose_schema()
    assert w_schema is not None
    assert {pt.individual for pt in w_schema.points} == {"A1", "A2", "B1", "B2"}


def test_wireless_rodent_glints_freezing_filters_and_12bit_albino(tmp_path: Path) -> None:
    n_f, fps = 26, 30
    frames: list[np.ndarray] = []
    gt = np.zeros((n_f, 2))
    for k in range(n_f):
        img = np.full((120, 160, 3), 190, dtype=np.uint8)
        cx, cy = 36.0 + 4.5 * min(k, 12), 62.0
        gt[k] = (cx, cy)
        _draw_segment(img[:, :, 0], (cx - 26.0, cy), (cx - 10.0, cy), 1.5, 45)
        img[:, :, 1] = img[:, :, 2] = img[:, :, 0]
        _draw_ellipse(img, cx, cy, 13.0, 8.0, 0.0, (35, 35, 35))
        _draw_ellipse(img, cx + 9.0, cy, 6.0, 4.5, 0.0, (30, 30, 30))
        if k < 12:
            _draw_ellipse(img, 135.0 - 3.0 * k, 22.0 + (k % 3) * 6.0, 5.0, 3.0, 0.0, (255,) * 3)
        frames.append(img)
    vid = _encode_rgb_video(tmp_path / "rodent_wm.mkv", frames, fps=fps)
    cam = _cam_input("cam_wm", vid, n_f, fps)
    for model in ("kalman", "ca", "ctrv", "imm", "particle"):
        res = _run_plugin(
            (cam,),
            {"preset": "rodent_wireless", "filter_model": model},
            out_dir=tmp_path / f"m_{model}",
        )
        ldr = _open_tracking(res.artifacts[0].path, fps=fps)
        tr = np.column_stack([_read_col(ldr, "centroid_x"), _read_col(ldr, "centroid_y")])
        assert float(np.sqrt(np.mean(np.sum((tr - gt) ** 2, axis=1)))) < 4.5
        if model == "kalman":
            frz = pl.read_csv(res.artifacts[1].path, comment_prefix="#")["is_freezing"].to_numpy()
            assert float(np.mean(frz[15:])) >= 0.85 and float(np.mean(frz[2:10])) <= 0.2

    rng = np.random.default_rng(42)
    bedding = np.clip(3000 + rng.integers(-360, 360, size=(96, 128)), 0, 4095).astype(np.uint16)
    u16_frames: list[np.ndarray] = []
    gt_alb = np.zeros((16, 2))
    yy, xx = np.ogrid[:96, :128]
    for k in range(16):
        plane = bedding.copy()
        cx, cy = 32.0 + 4.0 * k, 48.0
        gt_alb[k] = (cx, cy)
        plane[((xx - cx) / 13.0) ** 2 + ((yy - cy) / 8.5) ** 2 <= 1.0] = 3010
        u16_frames.append(plane)
    alb_vid = _encode_gray12_video(tmp_path / "albino12.mkv", u16_frames, fps=30)
    alb_res = _run_plugin(
        (_cam_input("cam_alb", alb_vid, 16, 30),),
        {"preset": "rodent_wireless", "polarity": "low_contrast_albino"},
        out_dir=tmp_path / "alb_out",
    )
    alb_ldr = _open_tracking(alb_res.artifacts[0].path, fps=30)
    alb_xy = np.column_stack([_read_col(alb_ldr, "centroid_x"), _read_col(alb_ldr, "centroid_y")])
    assert float(np.sqrt(np.mean(np.sum((alb_xy - gt_alb) ** 2, axis=1)))) < 4.0


def test_tethered_rodent_swinging_cable_beats_naive_threshold_and_leds(tmp_path: Path) -> None:
    n_f, fps = 28, 30
    frames: list[np.ndarray] = []
    gt, naive_centroids, naive_motion = np.zeros((n_f, 2)), np.zeros((n_f, 2)), np.zeros(n_f)
    prev_luma: np.ndarray | None = None
    for k in range(n_f):
        img = np.full((140, 180, 3), 228, dtype=np.uint8)
        cx, cy = 54.0 + 3.0 * min(k, 12), 96.0
        gt[k] = (cx, cy)
        mid = (90.0 + 58.0 * math.sin(0.65 * k), 48.0)
        for ch in range(3):
            _draw_segment(img[:, :, ch], (90.0, 2.0), mid, 2.0, 18)
            _draw_segment(img[:, :, ch], mid, (cx + 4.0, cy - 4.0), 2.0, 18)
        _draw_ellipse(img, cx, cy, 15.0, 11.0, 0.0, (22, 22, 22))
        az = math.radians(35.0)
        dx_b, dy_b = 5.5 * math.cos(az), 5.5 * math.sin(az)
        _draw_ellipse(img, cx + 4.0 + dx_b, cy + dy_b, 2.3, 2.3, 0.0, (250, 20, 20))
        _draw_ellipse(img, cx + 4.0 - dx_b, cy - dy_b, 2.3, 2.3, 0.0, (20, 30, 250))
        frames.append(img)

        luma = segmentation.to_luma_float(img)
        fg_naive = np.maximum(0.0, 228.0 - luma)
        ys, xs = np.nonzero(fg_naive >= segmentation.otsu_threshold(fg_naive))
        naive_centroids[k] = (float(np.mean(xs)), float(np.mean(ys)))
        if prev_luma is not None:
            naive_motion[k] = float(np.count_nonzero(np.abs(luma - prev_luma) > 12.0))
        prev_luma = luma

    assert float(np.sqrt(np.mean(np.sum((naive_centroids[14:] - gt[14:]) ** 2, axis=1)))) > 12.0
    assert float(np.mean(naive_motion[15:])) > 150.0
    vid = _encode_rgb_video(tmp_path / "tethered.mkv", frames, fps=fps)
    cfg: dict[str, object] = {
        "preset": "rodent_tethered_ephys",
        "wire_radius_px": 2,
        "body_radius_px": 13,
        "headstage_leds": True,
    }
    res = _run_plugin((_cam_input("cam_ephys", vid, n_f, fps),), cfg, out_dir=tmp_path)
    ldr = _open_tracking(res.artifacts[0].path, fps=fps)
    tr = np.column_stack([_read_col(ldr, "centroid_x"), _read_col(ldr, "centroid_y")])
    assert float(np.sqrt(np.mean(np.sum((tr[14:] - gt[14:]) ** 2, axis=1)))) < 2.5
    df = pl.read_csv(res.artifacts[1].path, comment_prefix="#")
    assert float(np.mean(df["is_freezing"].to_numpy()[16:])) == 1.0
    assert abs(float(np.median(df["head_azimuth_deg"].to_numpy()[14:])) - 35.0) < 8.0


def _test_stereo_cameras() -> tuple[CameraModel, CameraModel, Calibration]:
    k_mat = np.array([[180.0, 0.0, 80.0], [0.0, 180.0, 60.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    cam_a = CameraModel(
        "cam_a",
        (160, 120),
        k_mat,
        rotation=np.array([0.0, 0.18, 0.0]),
        translation=np.array([35.0, 0.0, 320.0]),
    )
    cam_b = CameraModel(
        "cam_b",
        (160, 120),
        k_mat,
        rotation=np.array([0.0, -0.18, 0.0]),
        translation=np.array([-35.0, 0.0, 320.0]),
    )
    return cam_a, cam_b, Calibration(cameras=(cam_a, cam_b))


def test_3_beacon_headstage_pose_3d() -> None:
    cam_a, cam_b, _cal = _test_stereo_cameras()
    tpl = np.array([[0.0, 0.0, 0.0], [12.0, 0.0, 0.0], [0.0, 9.0, 0.0]], dtype=np.float64)
    rot_gt = np.array(
        [[math.cos(0.4), -math.sin(0.4), 0.0], [math.sin(0.4), math.cos(0.4), 0.0], [0.0, 0.0, 1.0]]
    )
    trans_gt = np.array([10.0, -6.0, 15.0], dtype=np.float64)
    world_b = tpl @ rot_gt.T + trans_gt
    b2d = {
        "cam_a": [(float(p[0]), float(p[1])) for p in cam_a.project(world_b)],
        "cam_b": [(float(p[0]), float(p[1])) for p in cam_b.project(world_b)],
    }
    solved = de_cabling.solve_3_beacon_headstage_pose_3d({"cam_a": cam_a, "cam_b": cam_b}, b2d, tpl)
    assert solved is not None and float(np.linalg.norm(solved[1] - trans_gt)) < 0.5
    assert float(np.linalg.norm(solved[0] - rot_gt)) < 0.05


def test_calibrated_3d_triangulation(tmp_path: Path) -> None:
    cam_a, cam_b, cal = _test_stereo_cameras()
    n_f, fps = 20, 30
    xyz_gt = np.column_stack(
        [
            np.linspace(-25.0, 25.0, n_f),
            12.0 * np.sin(np.linspace(0.0, 2.0, n_f)),
            np.linspace(-10.0, 15.0, n_f),
        ]
    )
    fa_list, fb_list = [], []
    for k in range(n_f):
        ia, ib = np.full((120, 160, 3), 230, np.uint8), np.full((120, 160, 3), 230, np.uint8)
        pa, pb = cam_a.project(xyz_gt[k])[0], cam_b.project(xyz_gt[k])[0]
        _draw_ellipse(ia, float(pa[0]), float(pa[1]), 7.0, 5.0, 0.0, (25, 25, 25))
        _draw_ellipse(ib, float(pb[0]), float(pb[1]), 7.0, 5.0, 0.0, (25, 25, 25))
        fa_list.append(ia)
        fb_list.append(ib)
    va = _encode_rgb_video(tmp_path / "ca.mkv", fa_list, fps)
    vb = _encode_rgb_video(tmp_path / "cb.mkv", fb_list, fps)
    ca_in = _cam_input("cam_a", va, n_f, fps, camera_model=cam_a)
    cb_in = _cam_input("cam_b", vb, n_f, fps, camera_model=cam_b)
    res3d = _run_plugin(
        (ca_in, cb_in),
        {"preset": "rodent_wireless", "triangulate_3d": True},
        out_dir=tmp_path / "out3d",
        calibration=cal,
    )
    art_3d = next(a for a in res3d.artifacts if a.kind == "pose3d")
    assert companion_path(art_3d.path).exists() and AOLEksLoader().can_open(art_3d.path) >= 0.85
    df3 = pl.read_csv(art_3d.path, comment_prefix="#")
    xyz_est = np.column_stack(
        [df3["centroid_x"].to_numpy(), df3["centroid_y"].to_numpy(), df3["centroid_z"].to_numpy()]
    )
    assert float(np.sqrt(np.mean(np.sum((xyz_est - xyz_gt) ** 2, axis=1)))) < 3.5
