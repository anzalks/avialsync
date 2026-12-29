"""Deterministic 3D horizontal-ladder scene, multi-camera calibration, and frame renderer."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from scipy.spatial.transform import Rotation

from avialsync.core.artifact_io import _retrying
from avialsync.core.calibration import Calibration, CameraModel, write_calibration
from avialsync.core.physical_props import Ladder, LadderPoint, LadderStep, StepClick
from avialsync.core.prop_file import prop_path, write_ladder
from avialsync.core.timeline import TimeMap

DEMO_CAMERA_SIZE: tuple[int, int] = (640, 360)
TRACKING_SCORER = "DLC_3Dv5"
TRACKING_PART_NAMES: tuple[str, ...] = tuple(
    "left_toe left_paw left_elbow left_shoulder head "
    "right_shoulder right_elbow right_paw right_toe".split()
)
TRACKING_3D_PART_FIELDS: tuple[str, ...] = ("x", "y", "z", "likelihood")
TRACKING_2D_PART_FIELDS: tuple[str, ...] = ("x", "y", "likelihood")
TRACKING_2D_COLUMN_COUNT = len(TRACKING_PART_NAMES) * len(TRACKING_2D_PART_FIELDS)
TRACKING_2D_HEADER = ",".join(["scorer"] + ["DLC_2D"] * TRACKING_2D_COLUMN_COUNT)
DEMO_SKELETON: list[tuple[str, str]] = [
    (a, b) for a, b in zip(TRACKING_PART_NAMES[:-1], TRACKING_PART_NAMES[1:], strict=True)
]

LADDER_NAME = "Horizontal Ladder"
RUNG_COUNT = 11
RUNG_SPACING_MM = 24.0
LADDER_RAIL_Y_MM = 22.0
FLOOR_Z_MM = -18.0
RUNG_X: tuple[float, ...] = tuple(-120.0 + RUNG_SPACING_MM * idx for idx in range(RUNG_COUNT))

_CAMERA_SPECS: tuple[tuple[str, float, float, float], ...] = (
    ("camera_1", -52.0, 21.0, 408.0),
    ("camera_2", -84.0, 16.0, 405.0),
    ("camera_3", 58.0, 38.0, 480.0),
    ("camera_vfr", 128.0, 20.0, 430.0),
)
DEMO_CAMERA_MAPPINGS: dict[str, tuple[float, float]] = {
    "camera_1": (0.0, 0.0),
    "camera_2": (1.234, 0.0),
    "camera_3": (0.0, 3600.0),
    "camera_vfr": (0.0, 0.0),
}


def overlay_2d_config(video_path: Path) -> dict[str, Any]:
    """Build ``TrackingLoader`` config for a demo camera's 2D overlay table."""
    off, drift = DEMO_CAMERA_MAPPINGS.get(video_path.stem, (0.0, 0.0))
    extra = {k: v for k, v in (("offset", off), ("drift_ms_per_hour", drift)) if v}
    return {"fps": 30.0, "role": "overlay2d", "overlay_video": str(video_path), **extra}


def demo_frame_times(duration: float, vfr: bool, rate: float = 30.0) -> list[float]:
    """Return presentation times for one generated camera (VFR drops every 7th frame)."""
    times = [index / rate for index in range(int(round(duration * rate)))]
    return [s for idx, s in enumerate(times) if idx % 7 != 6] if vfr else times


def csv_matches(path: Path, expected_header: str, expected_rows: int | None = None) -> bool:
    """Return whether *path* begins with *expected_header* (and optional DLC row count)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        rows_ok = expected_rows is None or len(lines) == expected_rows + 3
        return bool(lines) and lines[0].strip() == expected_header and rows_ok
    except OSError:
        return False


def is_current_3d_pose(path: Path, expected_header: str) -> bool:
    """Return whether ``pose.csv`` uses the current mm-centered 3D ladder scene."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return (
            len(lines) > 3
            and lines[0].strip() == expected_header
            and float(lines[3].split(",")[1]) < 0.0
        )
    except (IndexError, OSError, ValueError):
        return False


def build_sensors_array() -> np.ndarray:
    """Return deterministic 1 kHz four-channel sensor values ``(10000, 5)``."""
    rng, t = np.random.default_rng(42), np.linspace(0.0, 10.0, 10_000)
    c0 = np.sin(2 * np.pi * 1.5 * t) + rng.normal(0.0, 0.1, len(t))
    c1 = np.cos(2 * np.pi * 0.5 * t) * np.exp(-t / 5)
    c2 = rng.normal(0.0, 1.0, len(t)).cumsum() * 0.1
    return np.column_stack((t, c0, c1, c2, np.sign(np.sin(2 * np.pi * 0.2 * t)) * 2.0))


def build_ephys_array() -> np.ndarray:
    """Return deterministic 10 kHz ephys values with gaps, NaNs, and sentinels."""
    rng = np.random.default_rng(43)
    rate_hz = 10_000
    times = np.linspace(0.0, 10.0, rate_hz * 10)
    keep = np.ones(len(times), dtype=bool)
    for gap_center in (2.5, 5.0, 8.0):
        center = int(gap_center * rate_hz)
        keep[center - 250 : center + 250] = False
    times = times[keep]
    electrode = np.sin(2 * np.pi * 5.0 * times) + rng.normal(0.0, 0.05, len(times))
    ttl = np.cos(2 * np.pi * 2.0 * times) * np.exp(-times / 8)
    electrode[rng.integers(0, len(times), size=len(times) // 1000)] = np.nan
    ttl[rng.integers(0, len(times), size=len(times) // 2000)] = -9999.0
    return np.column_stack((times, electrode, ttl))


def _look_at_camera(name: str, az_deg: float, el_deg: float, distance_mm: float) -> CameraModel:
    """Build a right-handed pinhole :class:`CameraModel` with world ``+Z`` projecting upward."""
    target = np.array([0.0, 0.0, 10.0], dtype=np.float64)
    az, el = math.radians(az_deg), math.radians(el_deg)
    offset = np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])
    cam_pos = target + distance_mm * offset
    forward = (target - cam_pos) / np.linalg.norm(target - cam_pos)
    right_raw = np.cross(forward, np.array([0.0, 0.0, 1.0], dtype=np.float64))
    right = right_raw / np.linalg.norm(right_raw)
    r_world_to_cam = np.ascontiguousarray(
        np.vstack((right, np.cross(forward, right), forward)), dtype=np.float64
    )
    rotvec = np.array(Rotation.from_matrix(r_world_to_cam).as_rotvec(), dtype=np.float64, copy=True)
    matrix = np.array([[780.0, 0.0, 320.0], [0.0, 780.0, 180.0], [0.0, 0.0, 1.0]])
    return CameraModel(
        name=name,
        size=DEMO_CAMERA_SIZE,
        matrix=matrix,
        distortions=np.zeros(5, dtype=np.float64),
        rotation=rotvec,
        translation=np.array(-(r_world_to_cam @ cam_pos), dtype=np.float64, copy=True),
    )


def demo_cameras() -> dict[str, CameraModel]:
    """Return the four calibrated multi-angle pinhole cameras keyed by stem."""
    return {name: _look_at_camera(name, az, el, dist) for name, az, el, dist in _CAMERA_SPECS}


def demo_calibration() -> Calibration:
    """Return the four-camera :class:`Calibration` for the demo horizontal ladder rig."""
    cams = demo_cameras()
    ordered = tuple(cams[spec[0]] for spec in _CAMERA_SPECS)
    return Calibration(cameras=ordered, metadata={"units": "mm", "source": "avialsync-demo"})


def build_demo_ladder(cameras: Mapping[str, CameraModel] | None = None) -> Ladder:
    """Build the 11-rung ``Horizontal Ladder`` prop with solved 4-camera click evidence."""
    cams = dict(cameras) if cameras is not None else demo_cameras()
    steps: list[LadderStep] = []
    for idx, rung_x in enumerate(RUNG_X):
        pts: list[LadderPoint] = []
        for rail_y in (-LADDER_RAIL_Y_MM, LADDER_RAIL_Y_MM):
            world_pt = np.array([[rung_x, rail_y, 0.0]], dtype=np.float64)
            clicks = tuple(
                StepClick(cam_name, 0, float(px[0, 0]), float(px[0, 1]))
                for cam_name, model in cams.items()
                for px in (model.project(world_pt),)
            )
            pts.append(LadderPoint(clicks=clicks))
        step = LadderStep(f"rung_{idx + 1}", f"Rung {idx + 1}", (pts[0], pts[1]))
        steps.append(step.resolved(cams))
    return Ladder(LADDER_NAME, tuple(steps), "calibration.toml", "mm", "side_rails")


def ensure_demo_rig_files(directory: Path, *, overwrite: bool = False) -> tuple[Path, Path]:
    """Ensure ``pose-3d/calibration.toml`` and ``Horizontal Ladder_prop.toml`` exist."""
    pose3d_dir = directory / "pose-3d"
    pose3d_dir.mkdir(parents=True, exist_ok=True)
    cal = demo_calibration()
    cal_path = pose3d_dir / "calibration.toml"
    if overwrite or not cal_path.is_file():
        write_calibration(cal_path, cal)
    ladder_file = prop_path(pose3d_dir, LADDER_NAME)
    if overwrite:
        _retrying(lambda: ladder_file.unlink(missing_ok=True))
    if not ladder_file.is_file():
        write_ladder(pose3d_dir, build_demo_ladder({c.name: c for c in cal.cameras}))
    return cal_path, ladder_file


def _solve_limb_xz(
    ax: np.ndarray, az: np.ndarray, bx: np.ndarray, bz: np.ndarray, length: float, bend_sign: float
) -> tuple[np.ndarray, np.ndarray]:
    """Solve equal-link 2-bone sagittal IK (``+1`` backward elbow, ``-1`` forward stifle/knee)."""
    vx, vz = bx - ax, bz - az
    dist = np.clip(np.hypot(vx, vz), 0.1, 2.0 * length - 1e-3)
    ux, uz = vx / dist, vz / dist
    proj = 0.5 * dist
    height = np.sqrt(np.maximum(0.0, length * length - proj * proj))
    return ax + ux * proj + bend_sign * uz * height, az + uz * proj - bend_sign * ux * height


def _solve_knee_xz(
    hx: np.ndarray, hz: np.ndarray, ax: np.ndarray, az: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    return _solve_limb_xz(hx, hz, ax, az, 19.5, -1.0)


def _pt3(x: float, y: float, z: float) -> np.ndarray:
    return np.array([x, y, z], dtype=np.float64)


def _stride_kinematics(times_master: np.ndarray) -> tuple[np.ndarray, ...]:
    t = np.asarray(times_master, dtype=np.float64).reshape(-1)
    s = np.clip(3.72 + 0.47 * t, 3.0, 8.999)
    half_idx = np.floor(s).astype(np.int64)
    u = s - half_idx
    even = (half_idx % 2) == 0
    m = half_idx // 2
    sigma = 0.5 * (1.0 - np.cos(np.pi * u))
    swing_z = 14.0 * np.sin(np.pi * u)
    x0 = RUNG_X[0]
    xl = np.where(even, x0 + 24.0 * (2 * m), x0 + 24.0 * (2 * m + 2.0 * sigma))
    zl = np.where(even, 0.0, swing_z)
    xr = np.where(even, x0 + 24.0 * ((2 * m - 1) + 2.0 * sigma), x0 + 24.0 * (2 * m + 1))
    zr = np.where(even, swing_z, 0.0)
    x_sh = x0 + 24.0 * (s - 0.35)
    z_sh = 38.0 + 1.2 * np.sin(2.0 * np.pi * s)
    return s, u, even, xl, zl, xr, zr, x_sh, z_sh


def world_pose_batch(times_master: np.ndarray) -> dict[str, np.ndarray]:
    """Evaluate exact rung-synchronized 3D world coordinates ``(N, 3)`` in ``mm``."""
    s, u, even, xl, zl, xr, zr, x_sh, z_sh = _stride_kinematics(times_master)
    n = len(s)
    xel, zel = _solve_limb_xz(x_sh, z_sh, xl, zl, 23.0, 1.0)
    xer, zer = _solve_limb_xz(x_sh, z_sh, xr, zr, 23.0, 1.0)
    zt_l = np.where(even, 0.0, np.maximum(0.0, zl - np.sin(np.pi * u)))
    zt_r = np.where(~even, 0.0, np.maximum(0.0, zr - np.sin(np.pi * u)))
    yl, yr, y0 = np.full(n, -11.0), np.full(n, 11.0), np.zeros(n)
    return {
        "left_toe": np.column_stack((xl + 5.5, yl, zt_l)),
        "left_paw": np.column_stack((xl, yl, zl)),
        "left_elbow": np.column_stack((xel, yl, zel)),
        "left_shoulder": np.column_stack((x_sh, yl, z_sh)),
        "head": np.column_stack((x_sh + 22.0, y0, z_sh + 8.5 + 0.7 * np.cos(2.0 * np.pi * s))),
        "right_shoulder": np.column_stack((x_sh, yr, z_sh)),
        "right_elbow": np.column_stack((xer, yr, zer)),
        "right_paw": np.column_stack((xr, yr, zr)),
        "right_toe": np.column_stack((xr + 5.5, yr, zt_r)),
    }


def visual_hindlimbs_at(t_master: float) -> dict[str, np.ndarray]:
    """Return untracked 3D rodent hindlimbs (diagonal gait), spine, ears, and tail at *t_master*."""
    s_a, u_a, ev_a, xl_a, _zl, xr_a, _zr, xsh_a, zsh_a = _stride_kinematics(np.array([t_master]))
    s, u, even = float(s_a[0]), float(u_a[0]), bool(ev_a[0])
    x_sh, z_sh = float(xsh_a[0]), float(zsh_a[0])
    sw_h = 12.5 * math.sin(math.pi * u)
    x_hl, z_hl = float(xr_a[0]) - 48.0, (sw_h if even else 0.0)
    x_hr, z_hr = float(xl_a[0]) - 48.0, (0.0 if even else sw_h)
    hx, hz = x_sh - 44.0, 35.5 + 1.0 * math.cos(2.0 * math.pi * s)
    ax_l, az_l = x_hl - (7.0 if even else 8.5), ((z_hl + 9.5) if even else 10.0)
    ax_r, az_r = x_hr - (8.5 if even else 7.0), (10.0 if even else (z_hr + 9.5))
    kx_a, kz_a = _solve_knee_xz(
        np.array([hx, hx]), np.array([hz, hz]), np.array([ax_l, ax_r]), np.array([az_l, az_r])
    )
    head_x, head_z = x_sh + 22.0, z_sh + 8.5 + 0.7 * math.cos(2.0 * math.pi * s)
    return {
        "pelvis_mid": _pt3(hx, 0.0, hz),
        "lumbar": _pt3(x_sh - 24.0, 0.0, z_sh + 3.5),
        "snout": _pt3(head_x + 10.0, 0.0, head_z - 3.5),
        "left_ear": _pt3(head_x - 4.0, -6.5, head_z + 6.5),
        "right_ear": _pt3(head_x - 4.0, 6.5, head_z + 6.5),
        "left_hip": _pt3(hx, -12.0, hz),
        "left_knee": _pt3(float(kx_a[0]), -12.0, float(kz_a[0])),
        "left_ankle": _pt3(ax_l, -12.0, az_l),
        "left_hind_paw": _pt3(x_hl, -12.0, z_hl),
        "left_hind_toe": _pt3(x_hl + 5.8, -12.0, max(0.0, z_hl - (1.2 if even else 0.0))),
        "right_hip": _pt3(hx, 12.0, hz),
        "right_knee": _pt3(float(kx_a[1]), 12.0, float(kz_a[1])),
        "right_ankle": _pt3(ax_r, 12.0, az_r),
        "right_hind_paw": _pt3(x_hr, 12.0, z_hr),
        "right_hind_toe": _pt3(x_hr + 5.8, 12.0, max(0.0, z_hr - (0.0 if even else 1.2))),
        "tail_base": _pt3(hx - 4.0, 0.0, hz - 2.0),
        "tail_mid1": _pt3(hx - 18.0, 2.2 * math.sin(math.pi * s), hz - 4.0),
        "tail_mid2": _pt3(hx - 31.0, 3.6 * math.sin(math.pi * s - 0.5), hz - 3.0),
        "tail_tip": _pt3(hx - 44.0, 4.4 * math.sin(math.pi * s - 0.9), hz - 1.5),
    }


def world_pose_at(t_master: float) -> dict[str, np.ndarray]:
    """Return ``{part_name: xyz_mm}`` with ``(3,)`` arrays at scalar *t_master*."""
    batch = world_pose_batch(np.array([t_master], dtype=np.float64))
    return {name: arr[0] for name, arr in batch.items()}


def _format_dlc_table(
    scorer: str, fields: tuple[str, ...], columns: list[np.ndarray], fmt: str
) -> str:
    n = len(fields)
    scorers = ",".join(["scorer", *([scorer] * (len(TRACKING_PART_NAMES) * n))])
    parts = ",".join(["bodyparts", *(p for p in TRACKING_PART_NAMES for _ in range(n))])
    coords = ",".join(["coords", *([*fields] * len(TRACKING_PART_NAMES))])
    mat = np.column_stack(columns)
    rows = [",".join([str(int(r[0])), *(format(v, fmt) for v in r[1:])]) for r in mat]
    return "\n".join((scorers, parts, coords, *rows)) + "\n"


def build_tracking_3d_csv_text(n_frames: int = 300, fps: float = 30.0) -> str:
    """Format the 3D DLC-style ``pose.csv`` table for *n_frames* at *fps*."""
    rng, frames = np.random.default_rng(44), np.arange(n_frames, dtype=np.float64)
    poses, columns = world_pose_batch(frames / fps), [frames]
    for name in TRACKING_PART_NAMES:
        xyz = poses[name] + rng.normal(0.0, 0.08, (n_frames, 3))
        columns.extend([xyz[:, 0], xyz[:, 1], xyz[:, 2], rng.uniform(0.92, 1.0, n_frames)])
    return _format_dlc_table(TRACKING_SCORER, TRACKING_3D_PART_FIELDS, columns, ".6f")


def build_tracking_2d_csv_text(
    camera: CameraModel,
    source_times: Sequence[float],
    *,
    offset: float = 0.0,
    drift_ms_per_hour: float = 0.0,
    seed: int = 101,
) -> str:
    """Format per-camera 2D DLC CSV aligned to *source_times* via ``TimeMap.to_master``."""
    rng, t_src = np.random.default_rng(seed), np.asarray(source_times, dtype=np.float64)
    n_frames = len(t_src)
    poses = world_pose_batch(TimeMap(offset, drift_ms_per_hour).to_master_array(t_src))
    columns: list[np.ndarray] = [np.arange(n_frames, dtype=np.float64)]
    for name in TRACKING_PART_NAMES:
        px = camera.project(poses[name]) + rng.normal(0.0, 0.12, (n_frames, 2))
        columns.extend([px[:, 0], px[:, 1], rng.uniform(0.92, 1.0, n_frames)])
    return _format_dlc_table("DLC_2D", TRACKING_2D_PART_FIELDS, columns, ".4f")


def tracking_csv_text(
    camera_name: str = "", source_times: Sequence[float] = (), seed: int = 101
) -> str:
    """Format either the 3D ``pose.csv`` table or one camera's 2D ``pose_<cam>.csv`` table."""
    if not camera_name or not source_times:
        return build_tracking_3d_csv_text()
    cam = demo_cameras()[camera_name]
    off, drift = DEMO_CAMERA_MAPPINGS[camera_name]
    return build_tracking_2d_csv_text(
        cam, source_times, offset=off, drift_ms_per_hour=drift, seed=seed
    )


def _draw_capsule(
    canvas: np.ndarray,
    p0: tuple[float, float],
    p1: tuple[float, float],
    radius: float,
    rgb_hi: tuple[int, int, int],
    rgb_lo: tuple[int, int, int],
    alpha_scale: float = 1.0,
) -> None:
    """Rasterize an anti-aliased shaded 2D capsule into *canvas* inside its tight bbox."""
    h, w, _ = canvas.shape
    pad = radius + 1.5
    x0, x1 = max(0, int(min(p0[0], p1[0]) - pad)), min(w, int(max(p0[0], p1[0]) + pad) + 2)
    y0, y1 = max(0, int(min(p0[1], p1[1]) - pad)), min(h, int(max(p0[1], p1[1]) + pad) + 2)
    if x0 >= x1 or y0 >= y1:
        return
    gx = np.arange(x0, x1, dtype=np.float32)[None, :]
    gy = np.arange(y0, y1, dtype=np.float32)[:, None]
    ax, ay = float(p0[0]), float(p0[1])
    bx, by = float(p1[0]) - ax, float(p1[1]) - ay
    denom = bx * bx + by * by
    t = np.clip(((gx - ax) * bx + (gy - ay) * by) / denom, 0.0, 1.0) if denom > 1e-6 else 0.0
    dx, dy = gx - (ax + t * bx), gy - (ay + t * by)
    cov = np.clip(float(radius) + 0.6 - np.hypot(dx, dy), 0.0, 1.0) * float(alpha_scale)
    if not np.any(cov > 0.0):
        return
    shade = np.clip(0.55 - 0.45 * (dy / max(float(radius), 1.0)), 0.0, 1.0)[..., None]
    hi, lo = np.array(rgb_hi, dtype=np.float32), np.array(rgb_lo, dtype=np.float32)
    a = cov[..., None]
    patch = canvas[y0:y1, x0:x1].astype(np.float32)
    canvas[y0:y1, x0:x1] = np.clip(patch * (1.0 - a) + (lo + shade * (hi - lo)) * a, 0.0, 255.0)


def _px2(point: np.ndarray) -> tuple[float, float]:
    return (float(point[0]), float(point[1]))


class DemoCameraRenderer:
    """Fast vectorized 3D-to-2D frame renderer for one calibrated demo camera."""

    def __init__(self, camera: CameraModel) -> None:
        self.camera = camera
        self._rot = camera.rotation_matrix()
        self._trans = camera.translation
        self._fx = float(camera.matrix[0, 0])
        self._backdrop = self._build_backdrop()

    def _project_depth(
        self, points: np.ndarray | Sequence[Sequence[float] | np.ndarray]
    ) -> tuple[np.ndarray, np.ndarray]:
        pts = np.atleast_2d(np.asarray(points, dtype=np.float64))
        cam_pts = pts @ self._rot.T + self._trans
        px = self.camera.project_normalised(cam_pts[:, :2] / cam_pts[:, 2:3])
        return px, cam_pts[:, 2]

    def _radius_px(self, radius_mm: float, depth_mm: float) -> float:
        return max(1.2, self._fx * radius_mm / max(depth_mm, 50.0))

    def _build_backdrop(self) -> np.ndarray:
        w, h = self.camera.size
        yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
        xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
        vig = np.clip(1.0 - 0.38 * (xx * xx + yy * yy), 0.35, 1.0)
        bg = np.empty((h, w, 3), dtype=np.uint8)
        for ch, base in enumerate((26.0, 32.0, 42.0)):
            bg[:, :, ch] = (base * vig + 8.0).astype(np.uint8)
        for gx in range(-140, 141, 35):
            seg, _ = self._project_depth([[gx, -66.0, FLOOR_Z_MM], [gx, 66.0, FLOOR_Z_MM]])
            _draw_capsule(bg, _px2(seg[0]), _px2(seg[1]), 0.9, (52, 62, 78), (44, 54, 68), 0.65)
        for gy in range(-60, 61, 30):
            seg, _ = self._project_depth([[-140.0, gy, FLOOR_Z_MM], [140.0, gy, FLOOR_Z_MM]])
            _draw_capsule(bg, _px2(seg[0]), _px2(seg[1]), 0.9, (52, 62, 78), (44, 54, 68), 0.65)

        ry0, ry1 = -LADDER_RAIL_Y_MM, LADDER_RAIL_Y_MM
        primitives: list[tuple[float, tuple[float, float], tuple[float, float], float, bool]] = []
        for px in (-120.0, 0.0, 120.0):
            for py in (ry0, ry1):
                seg, dep = self._project_depth([[px, py, FLOOR_Z_MM], [px, py, 0.0]])
                dm = float(np.mean(dep))
                primitives.append((dm, _px2(seg[0]), _px2(seg[1]), self._radius_px(1.8, dm), False))
        for rx in RUNG_X:
            seg, dep = self._project_depth([[rx, ry0, 0.0], [rx, ry1, 0.0]])
            dm = float(np.mean(dep))
            primitives.append((dm, _px2(seg[0]), _px2(seg[1]), self._radius_px(1.6, dm), True))
        for ry in (ry0, ry1):
            seg, dep = self._project_depth([[-128.0, ry, 0.0], [128.0, ry, 0.0]])
            dm = float(np.mean(dep))
            primitives.append((dm, _px2(seg[0]), _px2(seg[1]), self._radius_px(2.1, dm), False))
        for _d, p0, p1, rad, rung in sorted(primitives, key=lambda item: -item[0]):
            hi = (218, 226, 238) if rung else (148, 162, 182)
            lo = (118, 130, 148) if rung else (82, 94, 112)
            _draw_capsule(bg, p0, p1, rad, hi, lo)
        return bg

    def render_frame(self, t_master: float) -> np.ndarray:
        """Render one ``(360, 640, 3)`` RGB ``uint8`` frame at *t_master*."""
        frame = self._backdrop.copy()
        p, v = world_pose_at(t_master), visual_hindlimbs_at(t_master)
        sh_mid = 0.5 * (p["left_shoulder"] + p["right_shoulder"])
        paw_hi, paw_lo = (228, 188, 178), (150, 114, 106)
        body_specs = (
            (v["tail_base"], v["tail_mid1"], 2.5, (192, 162, 154), (122, 98, 92)),
            (v["tail_mid1"], v["tail_mid2"], 1.8, (192, 162, 154), (122, 98, 92)),
            (v["tail_mid2"], v["tail_tip"], 1.1, (198, 168, 160), (126, 102, 96)),
            (v["pelvis_mid"], v["lumbar"], 11.2, (186, 166, 146), (112, 96, 82)),
            (v["lumbar"], sh_mid, 10.6, (194, 174, 152), (118, 102, 88)),
            (sh_mid, p["head"], 8.2, (202, 182, 160), (124, 108, 94)),
            (p["head"], v["snout"], 5.0, (214, 190, 172), (138, 118, 104)),
            (p["head"], v["left_ear"], 3.6, (196, 166, 156), (124, 98, 90)),
            (p["head"], v["right_ear"], 3.6, (196, 166, 156), (124, 98, 90)),
            (v["left_hip"], v["left_knee"], 4.3, (166, 186, 216), (96, 114, 146)),
            (v["left_knee"], v["left_ankle"], 3.0, (172, 194, 226), (100, 120, 154)),
            (v["left_ankle"], v["left_hind_paw"], 2.2, paw_hi, paw_lo),
            (v["left_hind_paw"], v["left_hind_toe"], 1.9, paw_hi, paw_lo),
            (v["right_hip"], v["right_knee"], 4.3, (218, 182, 148), (142, 110, 80)),
            (v["right_knee"], v["right_ankle"], 3.0, (228, 192, 158), (150, 118, 86)),
            (v["right_ankle"], v["right_hind_paw"], 2.2, paw_hi, paw_lo),
            (v["right_hind_paw"], v["right_hind_toe"], 1.9, paw_hi, paw_lo),
            (p["left_shoulder"], p["left_elbow"], 3.0, (176, 198, 232), (102, 122, 156)),
            (p["left_elbow"], p["left_paw"], 2.5, (186, 210, 242), (110, 132, 168)),
            (p["left_paw"], p["left_toe"], 2.0, (236, 196, 186), (156, 120, 112)),
            (p["right_shoulder"], p["right_elbow"], 3.0, (232, 194, 156), (152, 118, 86)),
            (p["right_elbow"], p["right_paw"], 2.5, (242, 206, 168), (162, 128, 94)),
            (p["right_paw"], p["right_toe"], 2.0, (236, 196, 186), (156, 120, 112)),
        )
        sh0 = (float(v["pelvis_mid"][0]), 0.0, 0.0)
        sh1 = (float(p["head"][0]), 0.0, 0.0)
        pts3d = np.array(
            [sh0, sh1, *(pt for a3, b3, *_ in body_specs for pt in (a3, b3))], dtype=np.float64
        )
        px_all, dep_all = self._project_depth(pts3d)
        _draw_capsule(
            frame, _px2(px_all[0]), _px2(px_all[1]), 10.5, (14, 18, 24), (14, 18, 24), 0.35
        )
        dep_seg = 0.5 * (dep_all[2::2] + dep_all[3::2])
        for idx in np.argsort(-dep_seg):
            i = int(idx)
            _a, _b, r_mm, hi, lo = body_specs[i]
            p0, p1 = _px2(px_all[2 + 2 * i]), _px2(px_all[3 + 2 * i])
            _draw_capsule(frame, p0, p1, self._radius_px(r_mm, float(dep_seg[i])), hi, lo)
        return frame
