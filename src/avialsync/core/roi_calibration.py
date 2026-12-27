"""Click-based physical ROI calibration without checkerboards (Phase 4, D-266). Headless."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, TypeAlias

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

from avialsync.core import calibration as _cal
from avialsync.core import toml_format
from avialsync.core.calibration import Calibration, CameraModel
from avialsync.core.errors import CalibrationError

__all__ = [
    "CALIBRATION_MODES", "CALIBRATION_UNITS", "CalibrationAnchor", "PhysicalROICalibration",
    "build_multi_camera_roi_calibration", "calibration_from_dict", "calibration_to_dict",
    "calibration_toml_lines", "fit_arena_3d_alignment", "fit_camera_from_roi_3d",
    "fit_planar_homography", "fit_scale_2pt", "map_3d_to_arena",
    "map_physical_to_pixels", "map_pixels_to_physical",
]  # fmt: skip
CALIBRATION_MODES: Final = ("scale_2pt", "homography_planar", "box_3d_pnp", "arena_frame_3d")
CALIBRATION_UNITS: Final = ("mm", "cm", "m")
Mat3: TypeAlias = tuple[tuple[float, float, float], ...]
Vec3: TypeAlias = tuple[float, float, float]
CamOpt: TypeAlias = CameraModel | None
AncSeq: TypeAlias = Sequence["CalibrationAnchor"]
CalSeq: TypeAlias = Sequence["PhysicalROICalibration"]


def _f3(v: Any) -> Vec3:
    return (float(v[0]), float(v[1]), float(v[2]))


def _rms(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.sum((a - b) ** 2, axis=1))))


def _as_2d(raw: Any, cols: int, pad_z: bool = False) -> np.ndarray:
    arr = np.asarray(raw, dtype=np.float64)
    pts = np.empty((0, cols), dtype=np.float64) if arr.size == 0 else np.atleast_2d(arr)
    pts = np.column_stack([pts, np.zeros(len(pts))]) if pad_z and pts.shape[1] == 2 else pts
    return pts[:, :cols]


def _chk(units: str, pts: tuple[tuple[np.ndarray, int, str], ...] = ()) -> None:
    if units not in CALIBRATION_UNITS:
        raise CalibrationError(f"Units must be one of {CALIBRATION_UNITS}, got {units!r}.")
    for arr, rank, msg in pts:
        sv = np.linalg.svd(arr - arr.mean(axis=0), compute_uv=False)
        if len(sv) < rank or sv[rank - 1] <= 1e-4 * max(float(sv[0]), 1e-12):
            raise CalibrationError(msg)


@dataclass(frozen=True, slots=True)
class CalibrationAnchor:
    """One clicked image pixel paired with its physical arena coordinates."""

    anchor_id: str
    label: str
    pixel_xy: tuple[float, float]
    world_xyz: Vec3

    def __post_init__(self) -> None:
        px, wx = (float(self.pixel_xy[0]), float(self.pixel_xy[1])), _f3(self.world_xyz)
        if not np.isfinite((*px, *wx)).all():
            raise CalibrationError("CalibrationAnchor coordinates must be finite numbers.")
        object.__setattr__(self, "pixel_xy", px)
        object.__setattr__(self, "world_xyz", wx)


@dataclass(frozen=True, slots=True)
class PhysicalROICalibration:
    """Fitted click-based physical coordinate calibration for one camera or 3D source."""

    camera_id: str
    mode: str
    units: str
    anchors: tuple[CalibrationAnchor, ...]
    rms_px: float
    rms_units: float
    homography_3x3: Mat3 | None = None
    scale_origin_axis: tuple[float, float, float, float, float] | None = None
    fitted_camera: CamOpt = None
    rigid_3d_transform: tuple[Mat3, Vec3, float] | None = None
    part_heights: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        if (
            self.mode not in CALIBRATION_MODES
            or not np.isfinite([self.rms_px, self.rms_units]).all()
        ):
            raise CalibrationError(f"Invalid calibration mode {self.mode!r} or non-finite RMS.")
        _chk(self.units)
        ph = tuple((str(k), float(v)) for k, v in self.part_heights if math.isfinite(float(v)))
        object.__setattr__(self, "part_heights", ph)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PhysicalROICalibration):
            return NotImplemented
        ca, cb = self.fitted_camera, other.fitted_camera
        eq = ca is cb or bool(ca and cb and ca.size == cb.size and _cal.same_native_camera(ca, cb))
        ks = (
            "camera_id mode units anchors rms_px rms_units "
            "homography_3x3 scale_origin_axis rigid_3d_transform part_heights"
        ).split()
        return eq and all(getattr(self, k) == getattr(other, k) for k in ks)


def _warp_px(pts: np.ndarray, cam: CamOpt, *, distort: bool) -> np.ndarray:
    if cam is None:
        return pts.copy()
    fx, fy, cx, cy = cam.matrix[0, 0], cam.matrix[1, 1], cam.matrix[0, 2], cam.matrix[1, 2]
    if distort:
        u_xy = np.column_stack([(pts[:, 0] - cx) / fx, (pts[:, 1] - cy) / fy])
        return cam.project_normalised(u_xy)
    nm = cam.normalise(pts)
    return np.column_stack([fx * nm[:, 0] + cx, fy * nm[:, 1] + cy])


def _apply_h(h_mat: np.ndarray, pts_2d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    hom = np.column_stack([pts_2d, np.ones(len(pts_2d), dtype=np.float64)]) @ h_mat.T
    den = hom[:, 2]
    return hom[:, :2] / np.where(np.abs(den) > 1e-12, den, np.nan)[:, None], den


def fit_scale_2pt(camera_id: str, anchors: AncSeq, *, units: str = "mm") -> PhysicalROICalibration:
    """Fit a 2-click planar metric scale and axis calibration."""
    _chk(units)
    if len(anchors) < 2:
        raise CalibrationError("2-point scale calibration requires at least 2 clicked points.")
    a0, a1 = anchors[0], anchors[1]
    dx, dy = a1.pixel_xy[0] - a0.pixel_xy[0], a1.pixel_xy[1] - a0.pixel_xy[1]
    d_px, d_w = math.hypot(dx, dy), float(np.linalg.norm(np.asarray(a1.world_xyz) - a0.world_xyz))
    if d_px <= 1e-6 or d_w <= 1e-9:
        raise CalibrationError("2-point calibration anchors must have non-zero pixel/world span.")
    ax = (a0.pixel_xy[0], a0.pixel_xy[1], dx / d_px, dy / d_px, d_w / d_px)
    return PhysicalROICalibration(str(camera_id), "scale_2pt", units, (a0, a1), 0.0, 0.0, None, ax)


def fit_planar_homography(
    camera_id: str, anchors: AncSeq, *, units: str = "mm", camera_model: CamOpt = None
) -> PhysicalROICalibration:
    """Fit a planar homography from ``N >= 4`` coplanar clicked landmarks."""
    if len(anchors) < 4:
        raise CalibrationError("Planar homography calibration requires at least 4 clicked points.")
    px = np.asarray([a.pixel_xy for a in anchors], dtype=np.float64)
    wxyz = np.asarray([a.world_xyz for a in anchors], dtype=np.float64)
    if float(np.ptp(wxyz[:, 2])) > 1e-3:
        raise CalibrationError("Planar homography requires coplanar Z; use 3D box calibration.")
    wxy, ideal = wxyz[:, :2], _warp_px(px, camera_model, distort=False)
    _chk(units, ((px, 2, "Collinear pixel anchors."), (wxy, 2, "Collinear physical anchors.")))
    t_i, t_w = _cal._normalising_transform(ideal), _cal._normalising_transform(wxy)
    qn = np.column_stack([ideal, np.ones(len(ideal))]) @ t_i.T
    wn = np.column_stack([wxy, np.ones(len(wxy))]) @ t_w.T
    zn = np.zeros_like(wn)
    sys = np.vstack([np.hstack([zn, -wn, qn[:, 1:2] * wn]), np.hstack([wn, zn, -qn[:, 0:1] * wn])])
    gn0: np.ndarray = np.linalg.svd(sys)[2][-1].reshape(3, 3)
    if abs(float(gn0[2, 2])) <= 1e-12 or abs(float(np.linalg.det(gn0))) <= 1e-14:
        raise CalibrationError("Clicked anchors form a singular homography.")
    gn0, ti_inv = gn0 / float(gn0[2, 2]), np.linalg.inv(t_i)

    def _res(vec: np.ndarray) -> np.ndarray:
        pred, den = _apply_h(ti_inv @ (gn0 + np.append(vec, 0.0).reshape(3, 3)) @ t_w, wxy)
        sc = float(np.median(den))
        if not (math.isfinite(sc) and abs(sc) > 1e-9 and bool(np.all(den * np.sign(sc) > 1e-6))):
            return np.full(2 * len(px), 1e6)
        return (_warp_px(pred, camera_model, distort=True) - px).ravel()

    sol = least_squares(_res, np.zeros(8), loss="soft_l1", f_scale=2.0, max_nfev=1500)
    gf = ti_inv @ (gn0 + np.append(sol.x, 0.0).reshape(3, 3)) @ t_w
    worse = float(np.sum(_res(sol.x) ** 2)) > float(np.sum(_res(np.zeros(8)) ** 2))
    gf = (ti_inv @ gn0 @ t_w) if (abs(float(np.linalg.det(gf))) <= 1e-14 or worse) else gf
    hf = np.linalg.inv(gf)
    df_med = float(np.median(_apply_h(hf, ideal)[1]))
    hf = (-hf if df_med < 0.0 else hf) / max(abs(df_med), 1e-12)
    m_xy, d_chk = _apply_h(hf, ideal)
    r_id, d_inv = _apply_h(gf, wxy)
    if np.any(d_chk <= 1e-6) or np.any(d_inv * np.sign(np.median(d_inv)) <= 1e-9):
        raise CalibrationError("Homography crosses the horizon (self-intersecting anchor order).")
    rp, hm = _rms(_warp_px(r_id, camera_model, distort=True), px), tuple(_f3(r) for r in hf)
    return PhysicalROICalibration(
        str(camera_id), "homography_planar", units, tuple(anchors), rp, _rms(m_xy, wxy), hm
    )


def _seed_pnp(
    world: np.ndarray, pixels: np.ndarray, cx: float, cy: float, f_px: float
) -> tuple[np.ndarray, np.ndarray, float] | None:
    pm = _cal._direct_linear_transform(world, (pixels - np.array([cx, cy])) / f_px)
    u_m, s_m, vt_m = np.linalg.svd(pm[:, :3])
    sgn = 1.0 if np.linalg.det(u_m @ vt_m) >= 0.0 else -1.0
    rot, sc = u_m @ np.diag([1.0, 1.0, sgn]) @ vt_m, float(s_m[0] + s_m[1] + sgn * s_m[2]) / 3.0
    if sc <= 1e-12 or np.any((world @ rot.T + pm[:, 3] / sc)[:, 2] <= 1e-4):
        return None
    tvec, rvec = pm[:, 3] / sc, Rotation.from_matrix(rot).as_rotvec()
    km = np.array([[f_px, 0.0, cx], [0.0, f_px, cy], [0.0, 0.0, 1.0]])
    cam = CameraModel("s", (int(2 * cx), int(2 * cy)), km, rotation=rvec, translation=tvec)
    return rvec, tvec, _rms(cam.project(world), pixels)


def _ray_plane(cam: CameraModel, pixels: np.ndarray, height_z: float | np.ndarray) -> np.ndarray:
    out, fin = np.full((len(pixels), 3), np.nan), np.all(np.isfinite(pixels), axis=1)
    if np.any(fin):
        rot, cpos = cam.rotation_matrix(), -cam.rotation_matrix().T @ cam.translation
        rays = np.column_stack([cam.normalise(pixels[fin]), np.ones(int(np.sum(fin)))]) @ rot
        hz = np.broadcast_to(np.asarray(height_z, dtype=np.float64), (len(pixels),))[fin]
        ok_z = np.abs(rays[:, 2]) > 1e-8
        s_p = np.where(ok_z, (hz - float(cpos[2])) / np.where(ok_z, rays[:, 2], 1.0), -1.0)
        if np.any(ok := ok_z & (s_p > 0.0)):
            xy = cpos[None, :2] + s_p[ok, None] * rays[ok, :2]
            out[np.flatnonzero(fin)[ok]] = np.column_stack([xy, hz[ok]])
    return out


def fit_camera_from_roi_3d(
    camera_id: str, image_size: tuple[int, int], anchors: AncSeq, *, units: str = "mm"
) -> PhysicalROICalibration:
    """Fit a 7-DOF centered square-pixel ``CameraModel`` from ``N >= 6`` non-coplanar clicks."""
    wi, hi = int(image_size[0]), int(image_size[1])
    if wi <= 0 or hi <= 0 or len(anchors) < 6:
        raise CalibrationError("3D box camera calibration needs valid image_size and >= 6 clicks.")
    world = np.asarray([a.world_xyz for a in anchors], dtype=np.float64)
    pixels = np.asarray([a.pixel_xy for a in anchors], dtype=np.float64)
    _chk(units, ((world, 3, "3D box needs non-coplanar points."), (pixels, 2, "Collinear clicks.")))
    cx, cy, mdim = 0.5 * float(wi), 0.5 * float(hi), float(max(wi, hi))
    seeds = [
        (*s[:2], float(fv), s[2]) for fv in np.geomspace(0.35 * mdim, 5.0 * mdim, 13)
        if (s := _seed_pnp(world, pixels, cx, cy, float(fv))) is not None
    ]  # fmt: skip
    if not seeds:
        raise CalibrationError("Could not find a positive-depth 3D camera pose for these anchors.")
    br, bt, bf, _ = min(seeds, key=lambda x: x[3])

    def _cam(v: np.ndarray) -> CameraModel:
        fc = math.exp(float(v[6]))
        km = np.array([[fc, 0.0, cx], [0.0, fc, cy], [0.0, 0.0, 1.0]])
        return CameraModel(str(camera_id), (wi, hi), km, np.zeros(5), v[:3], v[3:6])

    def _res(v: np.ndarray) -> np.ndarray:
        ct = _cam(v)
        ok_d = bool(np.all((world @ ct.rotation_matrix().T + ct.translation)[:, 2] > 1e-4))
        return (ct.project(world) - pixels).ravel() if ok_d else np.full(2 * len(pixels), 1e6)

    bnds = ([-np.inf] * 6 + [math.log(0.15 * mdim)], [np.inf] * 6 + [math.log(15.0 * mdim)])
    sol = least_squares(_res, np.concatenate([br, bt, [math.log(bf)]]), bounds=bnds, loss="soft_l1")
    cam = _cam(np.asarray(sol.x, dtype=np.float64))
    rot = cam.rotation_matrix()
    if np.any((world @ rot.T + cam.translation)[:, 2] <= 1e-3):
        raise CalibrationError("Fitted camera places one or more anchors behind the lens.")
    hits, df = _ray_plane(cam, pixels, world[:, 2]), world - (-rot.T @ cam.translation)[None, :]
    rays = np.column_stack([cam.normalise(pixels), np.ones(len(pixels))]) @ rot
    rays /= np.maximum(np.linalg.norm(rays, axis=1, keepdims=True), 1e-12)
    perp_sq = np.sum((df - np.sum(df * rays, axis=1, keepdims=True) * rays) ** 2, axis=1)
    err = np.where(np.isfinite(hits[:, 0]), np.sum((hits - world) ** 2, 1), perp_sq)
    rp, ru = _rms(cam.project(world), pixels), float(np.sqrt(np.mean(err)))
    return PhysicalROICalibration(
        str(camera_id), "box_3d_pnp", units, tuple(anchors), rp, ru, fitted_camera=cam
    )


def build_multi_camera_roi_calibration(calibrations: CalSeq) -> Calibration:
    """Combine ``>= 2`` 3D-fitted ROI camera calibrations into a multi-camera ``Calibration``."""
    if len(calibrations) < 2:
        raise CalibrationError("Multi-camera calibration requires at least 2 calibrated cameras.")
    units, seen, cams = calibrations[0].units, set(), []
    for cal in calibrations:
        if cal.fitted_camera is None or cal.units != units or cal.camera_id in seen:
            raise CalibrationError(f"Invalid or mismatched 3D camera entry {cal.camera_id!r}.")
        seen.add(cal.camera_id)
        cams.append(replace(cal.fitted_camera, name=cal.camera_id))
    return Calibration(cameras=tuple(cams), metadata={"source": "roi_3d_clicks", "units": units})


def fit_arena_3d_alignment(
    camera_id: str, source_xyz: np.ndarray, target_xyz: np.ndarray, *,
    labels: Sequence[str] = (), units: str = "mm", fit_scale: bool = False,
) -> PhysicalROICalibration:  # fmt: skip
    """Fit an Umeyama ``SE(3)`` / ``Sim(3)`` alignment from ``N >= 3`` 3D landmark pairs."""
    src, tgt = np.asarray(source_xyz, dtype=np.float64), np.asarray(target_xyz, dtype=np.float64)
    if src.ndim != 2 or src.shape[1] != 3 or src.shape != tgt.shape:
        raise CalibrationError("source_xyz and target_xyz must have matching shape (N, 3).")
    idx = np.flatnonzero(np.isfinite(src).all(axis=1) & np.isfinite(tgt).all(axis=1))
    if len(idx) < 3:
        raise CalibrationError("3D arena alignment requires at least 3 finite 3D landmark pairs.")
    sf, tf = src[idx], tgt[idx]
    _chk(units, ((sf, 2, "Collinear source 3D points."), (tf, 2, "Collinear target 3D points.")))
    ms, mt = sf.mean(axis=0), tf.mean(axis=0)
    ds, dt = sf - ms, tf - mt
    u_m, s_v, vt_m = np.linalg.svd((dt.T @ ds) / float(len(sf)))
    d_sgn = np.array([1.0, 1.0, 1.0 if np.linalg.det(u_m) * np.linalg.det(vt_m) >= 0.0 else -1.0])
    rot = u_m @ np.diag(d_sgn) @ vt_m
    sc = float(np.sum(s_v * d_sgn) / float(np.mean(np.sum(ds**2, axis=1)))) if fit_scale else 1.0
    if sc <= 1e-9:
        raise CalibrationError("Fitted 3D scale is non-positive.")
    tv = mt - sc * (rot @ ms)
    ancs = tuple(
        CalibrationAnchor(
            f"a{k + 1}", str(labels[int(i)]) if int(i) < len(labels) else f"P{k + 1}",
            (0.0, 0.0), _f3(tf[k]),
        ) for k, i in enumerate(idx)
    )  # fmt: skip
    ru, rig = _rms(sc * (sf @ rot.T) + tv, tf), (tuple(_f3(r) for r in rot), _f3(tv), sc)
    return PhysicalROICalibration(
        str(camera_id), "arena_frame_3d", units, ancs, 0.0, ru, rigid_3d_transform=rig
    )


def _resolve_3d_cam(
    calib: PhysicalROICalibration, cam: CamOpt, need_h_pose: bool
) -> tuple[CamOpt, float, float]:
    z0 = calib.anchors[0].world_xyz[2] if calib.anchors else 0.0
    if calib.fitted_camera is not None or not (calib.homography_3x3 or calib.scale_origin_axis):
        return (calib.fitted_camera or cam), 0.0, 1.0
    hm = np.asarray(calib.homography_3x3, dtype=np.float64) if calib.homography_3x3 else None
    if not need_h_pose or cam is None or hm is None or abs(float(np.linalg.det(hm))) <= 1e-14:
        return None, z0, 1.0
    m_m = np.linalg.inv(cam.matrix) @ np.linalg.inv(hm)
    ref = np.mean([a.world_xyz[:2] for a in calib.anchors], axis=0) if calib.anchors else (0.0, 0.0)
    m_m = -m_m if float((m_m @ np.array([ref[0], ref[1], 1.0]))[2]) < 0.0 else m_m
    n1, n2 = float(np.linalg.norm(m_m[:, 0])), float(np.linalg.norm(m_m[:, 1]))
    if n1 <= 1e-12 or n2 <= 1e-12:
        return None, z0, 1.0
    lam = 2.0 / (n1 + n2)
    r1, r2 = lam * m_m[:, 0], lam * m_m[:, 1]
    u_m, _, vt_m = np.linalg.svd(np.column_stack([r1, r2, np.cross(r1, r2)]))
    rot = u_m @ np.diag([1.0, 1.0, 1.0 if np.linalg.det(u_m @ vt_m) >= 0.0 else -1.0]) @ vt_m
    tf = lam * m_m[:, 2] - rot[:, 2] * z0
    pc = replace(cam, rotation=Rotation.from_matrix(rot).as_rotvec(), translation=tf)
    return pc, z0, (1.0 if float((-rot.T @ tf)[2]) >= z0 else -1.0)


def _map_scale_2d(cal: PhysicalROICalibration, pts: np.ndarray, *, to_px: bool) -> np.ndarray:
    assert cal.scale_origin_axis is not None
    ox, oy, ux, uy, sc = cal.scale_origin_axis
    wx, wy = cal.anchors[0].world_xyz[:2] if cal.anchors else (0.0, 0.0)
    a2 = cal.anchors[1].world_xyz[:2] if len(cal.anchors) >= 2 else (wx + 1.0, wy)
    d = math.hypot(dx := a2[0] - wx, dy := a2[1] - wy)
    ex, ey = (dx / d, dy / d) if d > 1e-9 else (1.0, 0.0)
    rx, ry = (pts[:, 0] - wx, pts[:, 1] - wy) if to_px else (pts[:, 0] - ox, pts[:, 1] - oy)
    if to_px:
        du, dv = (rx * ex + ry * ey) / sc, (-rx * ey + ry * ex) / sc
        return np.column_stack([ox + du * ux - dv * uy, oy + du * uy + dv * ux])
    du, dv = (rx * ux + ry * uy) * sc, (-rx * uy + ry * ux) * sc
    return np.column_stack([wx + du * ex - dv * ey, wy + du * ey + dv * ex])


def map_pixels_to_physical(
    calib: PhysicalROICalibration, pixels_xy: np.ndarray, *,
    height_z: float = 0.0, camera_model: CamOpt = None,
) -> np.ndarray:  # fmt: skip
    """Map ``(T, 2)`` pixel coordinates to ``(T, 3)`` physical ``(X, Y, Z)`` in ``calib.units``."""
    pts, hz = _as_2d(pixels_xy, 2), float(height_z)
    z_fl = calib.anchors[0].world_xyz[2] if calib.anchors else 0.0
    pc, z0, sgn = _resolve_3d_cam(calib, camera_model, abs(hz - z_fl) > 1e-9)
    if pc is not None:
        op = _ray_plane(pc, pts, z0 + sgn * (hz - z0))
        op[np.isfinite(op[:, 0]), 2] = hz
        return op
    if calib.homography_3x3 is None and calib.scale_origin_axis is None:
        raise CalibrationError(f"Calibration {calib.camera_id!r} ({calib.mode}) cannot map 2D.")
    out, fin = np.full((len(pts), 3), np.nan), np.all(np.isfinite(pts), axis=1)
    if not np.any(fin):
        return out
    if calib.homography_3x3 is not None:
        hm = np.asarray(calib.homography_3x3, dtype=np.float64)
        xy, den = _apply_h(hm, _warp_px(pts[fin], camera_model, distort=False))
        out[vi := np.flatnonzero(fin)[den > 1e-6], :2], out[vi, 2] = xy[den > 1e-6], hz
    else:
        out[fin, :2], out[fin, 2] = _map_scale_2d(calib, pts[fin], to_px=False), hz
    return out


def map_physical_to_pixels(
    calib: PhysicalROICalibration, world_xyz: np.ndarray, *, camera_model: CamOpt = None
) -> np.ndarray:
    """Project ``(T, 3)`` physical ``(X, Y, Z)`` points back to ``(T, 2)`` camera pixels."""
    pts = _as_2d(world_xyz, 3, pad_z=True)
    out, fin = np.full((len(pts), 2), np.nan), np.all(np.isfinite(pts), axis=1)
    z_fl = calib.anchors[0].world_xyz[2] if calib.anchors else 0.0
    nz = bool(np.any(fin) and np.any(np.abs(pts[fin, 2] - z_fl) > 1e-9))
    pc, z0, sgn = _resolve_3d_cam(calib, camera_model, nz)
    if pc is None and calib.homography_3x3 is None and calib.scale_origin_axis is None:
        raise CalibrationError(f"Calibration {calib.camera_id!r} ({calib.mode}) cannot project 2D.")
    if not np.any(fin):
        return out
    if pc is not None:
        adj = np.column_stack([pts[fin, :2], z0 + sgn * (pts[fin, 2] - z0)])
        if np.any(ok := (adj @ pc.rotation_matrix().T + pc.translation)[:, 2] > 1e-6):
            out[np.flatnonzero(fin)[ok]] = pc.project(adj[ok])
    elif calib.homography_3x3 is not None:
        gi = np.linalg.inv(np.asarray(calib.homography_3x3, dtype=np.float64))
        ideal, den = _apply_h(gi, pts[fin, :2])
        if np.any(ok := (den * np.sign(gi[2, 2] if abs(gi[2, 2]) > 1e-9 else 1.0)) > 1e-9):
            out[np.flatnonzero(fin)[ok]] = _warp_px(ideal[ok], camera_model, distort=True)
    else:
        out[fin] = _map_scale_2d(calib, pts[fin, :2], to_px=True)
    return out


def map_3d_to_arena(calib: PhysicalROICalibration, points_xyz: np.ndarray) -> np.ndarray:
    """Transform ``(T, 3)`` 3D landmarks into aligned arena axes via ``rigid_3d_transform``."""
    if calib.rigid_3d_transform is None:
        raise CalibrationError(f"Calibration {calib.camera_id!r} has no 3D rigid arena transform.")
    pts, (rt, tt, sc) = _as_2d(points_xyz, 3), calib.rigid_3d_transform
    out, fin = np.full((len(pts), 3), np.nan), np.all(np.isfinite(pts), axis=1)
    if np.any(fin):
        out[fin] = float(sc) * (pts[fin] @ np.asarray(rt, dtype=np.float64).T) + np.asarray(tt)
    return out


def calibration_to_dict(cal: PhysicalROICalibration) -> dict[str, Any]:
    """Serialise *cal* to a JSON- and TOML-compatible dictionary (no ``None`` values)."""
    c, rg = cal.fitted_camera, cal.rigid_3d_transform
    ancs = [
        dict(anchor_id=a.anchor_id, label=a.label, pixel_xy=[*a.pixel_xy], world_xyz=[*a.world_xyz])
        for a in cal.anchors
    ]
    raw = dict(
        camera_id=cal.camera_id, mode=cal.mode, units=cal.units,
        rms_px=float(cal.rms_px), rms_units=float(cal.rms_units), anchors=ancs,
        homography_3x3=[list(r) for r in cal.homography_3x3] if cal.homography_3x3 else None,
        scale_origin_axis=list(cal.scale_origin_axis) if cal.scale_origin_axis else None,
        fitted_camera=dict(name=c.name, size=[*c.size], matrix=c.matrix.tolist(),
            distortions=c.distortions.tolist(), rotation=c.rotation.tolist(),
            translation=c.translation.tolist()) if c else None,
        rigid_3d_transform=dict(
            rotation=[list(r) for r in rg[0]], translation=[*rg[1]], scale=float(rg[2])
        ) if rg else None,
        part_heights=dict(cal.part_heights) if cal.part_heights else None,
    )  # fmt: skip
    return {k: v for k, v in raw.items() if v is not None}


def calibration_from_dict(raw: Mapping[str, Any]) -> PhysicalROICalibration:
    """Deserialise a :class:`PhysicalROICalibration` from a JSON or TOML dictionary payload."""
    ancs = tuple(
        CalibrationAnchor(
            str(a.get("anchor_id", f"a{i + 1}")), str(a.get("label", "")),
            (float(a["pixel_xy"][0]), float(a["pixel_xy"][1])), _f3(a["world_xyz"]),
        ) for i, a in enumerate(raw.get("anchors") or ()) if isinstance(a, Mapping)
    )  # fmt: skip
    hr, sr = raw.get("homography_3x3"), raw.get("scale_origin_axis")
    cr, rr, pr = raw.get("fitted_camera"), raw.get("rigid_3d_transform"), raw.get("part_heights")
    st = (float(sr[0]), float(sr[1]), float(sr[2]), float(sr[3]), float(sr[4])) if sr else None
    cam = None if not isinstance(cr, Mapping) else CameraModel(
        str(cr.get("name", raw.get("camera_id", ""))), (int(cr["size"][0]), int(cr["size"][1])),
        np.asarray(cr["matrix"], float).reshape(3, 3),
        np.asarray(cr.get("distortions", [0.0] * 5), float),
        np.array(cr["rotation"], float).reshape(3), np.array(cr["translation"], float).reshape(3),
    )  # fmt: skip
    rig = None if not isinstance(rr, Mapping) else (
        tuple(_f3(r) for r in rr["rotation"]), _f3(rr["translation"]), float(rr.get("scale", 1.0))
    )  # fmt: skip
    ph = tuple((str(k), float(v)) for k, v in (pr.items() if isinstance(pr, Mapping) else pr or ()))
    return PhysicalROICalibration(
        str(raw["camera_id"]), str(raw["mode"]), str(raw.get("units", "mm")),
        ancs, float(raw.get("rms_px", 0.0)), float(raw.get("rms_units", 0.0)),
        tuple(_f3(r) for r in hr) if hr else None, st, cam, rig, ph,
    )  # fmt: skip


def calibration_toml_lines(calib: PhysicalROICalibration) -> list[str]:
    """Format *calib* as TOML 1.0 ``[calibration]`` tables for ``_avialroi.toml``."""
    data, lines, fv = calibration_to_dict(calib), ["", "[calibration]"], toml_format.toml_value
    top = "camera_id mode units rms_px rms_units homography_3x3 scale_origin_axis".split()
    lines.extend(f"{k} = {fv(data[k])}" for k in top if k in data)
    for sub in ("fitted_camera", "rigid_3d_transform", "part_heights"):
        if isinstance(tbl := data.get(sub), Mapping) and tbl:
            lines.extend(["", f"[calibration.{sub}]"])
            lines.extend(f"{toml_format.toml_key(str(k))} = {fv(v)}" for k, v in tbl.items())
    for anc in data.get("anchors", ()):
        lines.extend(["", "[[calibration.anchors]]", *(f"{k} = {fv(v)}" for k, v in anc.items())])
    return lines
