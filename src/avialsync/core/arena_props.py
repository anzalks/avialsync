"""Headless arena, maze, operant, and locomotor apparatus props (Phase B3).

Supports multi-camera calibrated 3D placement (``points_3d``) and single-camera
metric perspective placement via lens-aware :class:`~avialsync.core.plane_view.PlaneView`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from avialsync.core import arena_shapes as _ash
from avialsync.core.arena_shapes import (
    ARENA_SHAPE_LABELS,
    ARENA_SHAPES,
    CIRC_SHAPES,
    TWO_CLICK_SHAPES,
    Pair2,
    Vec3,
    unit_scale,
)
from avialsync.core.calibration import CameraModel, triangulate
from avialsync.core.errors import CalibrationError, PropModelError
from avialsync.core.plane_view import PlaneView
from avialsync.core.prop_context import PropContext

if TYPE_CHECKING:
    from avialsync.core.physical_props import Point3, StepClick
    from avialsync.core.prop_kinematics_helpers import AffinePlaneMap

    Wire3D = tuple[tuple[tuple[Point3, ...], bool], ...]

__all__ = [
    "ARENA_SHAPE_LABELS",
    "ARENA_SHAPES",
    "ArenaProp",
    "ArenaZone",
    "arena_expected_clicks",
    "triangulate_arena_clicks",
]

Cam = CameraModel | None
Wire2D = tuple[tuple[tuple[Pair2, ...], bool], ...]
_CENTERED = frozenset(ARENA_SHAPES) - {
    "open_field_box",
    "multi_well",
    *TWO_CLICK_SHAPES,
}
_DEFAULT_L = {"beam": 800.0, "rotarod": 300.0, "pendulum": 200.0, "operant_lever": 60.0}
_DEFAULT_R = {"water_maze": 600.0, "barnes": 450.0, "rotarod": 30.0, "zone_object": 40.0}


def arena_expected_clicks(shape: str) -> int:
    """Recommended click count for 1-camera or multi-camera placement of *shape*."""
    return 2 if shape in TWO_CLICK_SHAPES else 4


@dataclass(frozen=True)
class ArenaZone:
    """Named 2D polygon zone (with optional interior holes) in arena-plane ``(u, v)``."""

    zone_id: str
    label: str
    polygon: tuple[Pair2, ...]
    holes: tuple[tuple[Pair2, ...], ...] = ()

    def __post_init__(self) -> None:
        if not self.zone_id or not self.label or len(self.polygon) < 3:
            raise PropModelError("An arena zone needs an id, label, and >= 3 vertices.")
        if any(len(p) != 2 or not all(map(math.isfinite, p)) for p in self.polygon):
            raise PropModelError("Arena zone polygon coordinates must be finite 2D pairs.")
        for hole in self.holes:
            if len(hole) < 3 or any(len(p) != 2 or not all(map(math.isfinite, p)) for p in hole):
                raise PropModelError("Arena zone holes need >= 3 finite 2D vertices.")

    def centroid(self) -> Pair2:
        """Area-weighted geometric centroid of the zone (accounting for any holes)."""
        from avialsync.core.prop_kinematics_helpers import polygon_centroid_with_holes

        return polygon_centroid_with_holes(self.polygon, self.holes)


def _project_pt3(cam: CameraModel, pt3: Point3) -> Pair2 | None:
    cam_pt = cam.rotation_matrix() @ np.asarray(pt3) + cam.translation
    if float(cam_pt[2]) <= 1e-6:
        return None
    norm_xy = np.array([[float(cam_pt[0] / cam_pt[2]), float(cam_pt[1] / cam_pt[2])]])
    if not bool(cam.valid_distortion_mask(norm_xy)[0]):
        return None
    px = cam.project_normalised(norm_xy)[0]
    return (float(px[0]), float(px[1])) if np.isfinite(px).all() else None


@dataclass(frozen=True)
class ArenaProp:
    """Typed behavioural arena, maze, beam, rotarod, object, plate, lever, or pendulum."""

    name: str
    shape: str
    clicks: tuple[StepClick, ...] = ()
    points_3d: tuple[Point3, ...] = ()
    params: tuple[tuple[str, float], ...] = ()
    units: str = "mm"
    camera: str = ""
    context: PropContext = PropContext()
    anchor_clicks: tuple[tuple[StepClick, ...], ...] = ()

    def __post_init__(self) -> None:
        bad = not self.name or self.shape not in ARENA_SHAPES
        if bad or self.units not in ("", "mm", "cm", "m"):
            raise PropModelError("An arena prop needs a name, valid shape, and supported units.")
        if any(len(pt) != 3 or not all(map(math.isfinite, pt)) for pt in self.points_3d):
            raise PropModelError("Arena 3D anchor points must be finite 3D coordinates.")
        clean = []
        for k, v in self.params:
            if not k or isinstance(v, bool) or not math.isfinite(float(v)):
                raise PropModelError("Arena parameters need non-empty keys and finite values.")
            clean.append((str(k), float(v)))
        object.__setattr__(self, "params", tuple(clean))
        norm_groups = tuple(tuple(g) for g in self.anchor_clicks if g)
        object.__setattr__(self, "anchor_clicks", norm_groups)
        if norm_groups and not self.clicks:
            object.__setattr__(self, "clicks", tuple(c for g in norm_groups for c in g))

    def param(self, key: str, default: float = 0.0) -> float:
        """Return parameter *key*, or *default* when absent."""
        return dict(self.params).get(key, float(default))

    def has_3d(self) -> bool:
        """Whether this arena carries calibrated 3D world placement."""
        return len(self.points_3d) >= 2

    def grouped_anchor_clicks(self) -> tuple[tuple[StepClick, ...], ...]:
        """Return per-anchor multi-camera click groups for re-triangulation."""
        if self.anchor_clicks:
            return self.anchor_clicks
        if not self.clicks:
            return ()
        groups: list[list[StepClick]] = []
        seen_cams: set[str] = set()
        for ck in self.clicks:
            if ck.camera in seen_cams:
                groups.append([ck])
                seen_cams = {ck.camera}
            else:
                if not groups:
                    groups.append([])
                groups[-1].append(ck)
                seen_cams.add(ck.camera)
        return tuple(tuple(g) for g in groups)

    def _dims(self) -> tuple[float, float, float]:
        us = unit_scale(self.units)
        pts = np.asarray(self.points_3d, dtype=np.float64) if self.has_3d() else None
        s01 = float(np.linalg.norm(pts[1] - pts[0])) if pts is not None else 0.0
        if self.shape == "multi_well":
            rows = max(1, int(round(self.param("rows", 2.0))))
            cols = max(1, int(round(self.param("cols", 3.0))))
            pitch = max(1.0 * us, self.param("pitch", 36.0 * us))
            def_w, def_l = (cols + 0.5) * pitch, (rows + 0.5) * pitch
        else:
            def_w = 25.0 * us if self.shape in ("beam", "operant_lever") else 400.0 * us
            def_l = _DEFAULT_L.get(self.shape, 400.0) * us
        is_box = self.shape in ("open_field_box", "multi_well")
        w = self.param("width", s01 if (is_box and s01 > 0.0) else def_w)
        ln = self.param("length", s01 if (self.shape in TWO_CLICK_SHAPES and s01 > 0.0) else def_l)
        if pts is not None and len(pts) >= 3 and is_box and self.param("length", 0.0) <= 0.0:
            u_hat = (pts[1] - pts[0]) / max(s01, 1e-9)
            d2 = pts[2] - pts[0]
            perp = float(np.linalg.norm(d2 - float(d2 @ u_hat) * u_hat))
            ln = perp if perp > 1e-6 else ln
        r = self.param("radius", 0.0)
        if r <= 0.0 and pts is not None and len(pts) >= 3 and self.shape in CIRC_SHAPES:
            _, ax_u, ax_v, _ = self._raw_axes(pts)
            _, r = _ash.fit_2d_circle(
                np.column_stack([(pts - pts[0]) @ ax_u, (pts - pts[0]) @ ax_v])
            )
        elif r <= 0.0:
            def_r = _DEFAULT_R.get(self.shape, 250.0) * us
            r = 0.5 * s01 if (self.shape in _CENTERED and s01 > 0.0) else def_r
        return max(1e-3, w), max(1e-3, ln), max(1e-3, r)

    @staticmethod
    def _raw_axes(pts: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        diff = pts[1] - pts[0]
        ax_u = diff / max(float(np.linalg.norm(diff)), 1e-9)
        if len(pts) >= 3:
            _, s, vh = np.linalg.svd(pts - np.mean(pts, axis=0))
            if len(s) >= 2 and s[1] > 1e-6 * max(1.0, s[0]):
                sign = -1.0 if float(np.dot(vh[-1], np.cross(ax_u, pts[2] - pts[0]))) < 0.0 else 1.0
                ax_w = sign * vh[-1]
                ax_u = ax_u - float(ax_u @ ax_w) * ax_w
                ax_u = ax_u / max(float(np.linalg.norm(ax_u)), 1e-9)
                return pts[0], ax_u, np.cross(ax_w, ax_u), ax_w
        up = np.array([0.0, 0.0, 1.0] if abs(float(ax_u[2])) < 0.9 else [0.0, 1.0, 0.0])
        ax_v = np.cross(up, ax_u)
        ax_v = ax_v / max(float(np.linalg.norm(ax_v)), 1e-9)
        return pts[0], ax_u, ax_v, np.cross(ax_u, ax_v)

    def _frame_3d(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
        if not self.has_3d():
            return None
        pts = np.asarray(self.points_3d, dtype=np.float64)
        if self.shape == "pendulum":
            piv, bob = (pts[1], pts[0]) if pts[1, 2] > pts[0, 2] + 1e-6 else (pts[0], pts[1])
            ax_v = (bob - piv) / max(float(np.linalg.norm(bob - piv)), 1e-9)
            fb = np.array([1.0, 0.0, 0.0] if abs(float(ax_v[0])) < 0.9 else [0.0, 1.0, 0.0])
            ref = (pts[2] - piv) if len(pts) >= 3 else fb
            lat = ref - float(ref @ ax_v) * ax_v
            ax_u = lat / max(float(np.linalg.norm(lat)), 1e-9)
            return piv, ax_u, ax_v, np.cross(ax_u, ax_v)
        base, ax_u, ax_v, ax_w = self._raw_axes(pts)
        if self.shape == "y_maze":
            return pts[0], ax_u, ax_v, ax_w
        if self.shape == "t_maze":
            v_neg = -ax_u
            return pts[0], np.cross(v_neg, ax_w), v_neg, ax_w
        if self.shape == "plus_maze" and len(pts) >= 4:
            orig = np.mean(pts[:4], axis=0)
            if float(ax_w[2]) < 0.0:
                ax_w = -ax_w
            u_raw = (pts[0] - pts[2]) - float((pts[0] - pts[2]) @ ax_w) * ax_w
            u_n = float(np.linalg.norm(u_raw))
            u_ax = u_raw / u_n if u_n > 1e-6 else ax_u
            return orig, u_ax, np.cross(ax_w, u_ax), ax_w
        if self.shape in CIRC_SHAPES and len(pts) >= 3:
            c2, _ = _ash.fit_2d_circle(np.column_stack([(pts - base) @ ax_u, (pts - base) @ ax_v]))
            origin = base + c2[0] * ax_u + c2[1] * ax_v
            u_dir = (pts[0] - origin) - float((pts[0] - origin) @ ax_w) * ax_w
            if float(np.linalg.norm(u_dir)) > 1e-6:
                ax_u = u_dir / float(np.linalg.norm(u_dir))
                ax_v = np.cross(ax_w, ax_u)
            return origin, ax_u, ax_v, ax_w
        if self.shape in _CENTERED:
            two_pt_obj = self.shape == "zone_object" and len(pts) == 2
            return (pts[0] if two_pt_obj else np.mean(pts, axis=0)), ax_u, ax_v, ax_w
        return base, ax_u, ax_v, ax_w

    def plane_to_3d(self, u: float, v: float, w: float = 0.0) -> Point3 | None:
        if (f := self._frame_3d()) is None:
            return None
        pt = f[0] + u * f[1] + v * f[2] + w * f[3]
        return (float(pt[0]), float(pt[1]), float(pt[2]))

    def world_to_plane(self, points_xyz: np.ndarray) -> np.ndarray | None:
        if (f := self._frame_3d()) is None:
            return None
        rel = np.atleast_2d(np.asarray(points_xyz, dtype=np.float64)) - f[0][None, :]
        return np.column_stack([rel @ f[1], rel @ f[2], rel @ f[3]])

    def _camera_clicks(self, camera_name: str = "") -> list[Pair2]:
        target = camera_name or self.camera
        return [(float(c.x), float(c.y)) for c in self.clicks if not target or c.camera == target]

    def _two_click_basis(self, cam: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, float] | None:
        img = self._camera_clicks(cam)
        if len(img) < 2:
            return None
        a0, a1 = np.asarray(img[0], dtype=np.float64), np.asarray(img[1], dtype=np.float64)
        if self.shape == "pendulum":
            piv, bob = (a1, a0) if a1[1] < a0[1] - 1e-6 else (a0, a1)
            vec = bob - piv
            span = float(np.linalg.norm(vec))
            if span <= 1e-6:
                return None
            e_v = vec / span
            return piv, np.array([e_v[1], -e_v[0]]), e_v, self._dims()[1] / span
        vec = a1 - a0
        span = float(np.linalg.norm(vec))
        if span <= 1e-6:
            return None
        e_u = vec / span
        return a0, e_u, np.array([-e_u[1], e_u[0]]), self._dims()[1] / span

    def _plane_anchors_2d(self) -> tuple[tuple[Pair2, ...], ...]:
        return _ash.plane_anchors_for(self, *self._dims())

    def plane_view_for(
        self, camera_name: str = "", camera_model: Cam = None
    ) -> PlaneView | AffinePlaneMap | None:
        img = self._camera_clicks(camera_name)
        if len(img) < 4:
            return None
        if self.shape == "t_maze":
            from avialsync.core.prop_kinematics_helpers import fit_t_maze_affine

            hr, _aw, al = _ash.maze_dims(self)
            return fit_t_maze_affine(hr + al, img, camera_model)
        for anchors in self._plane_anchors_2d():
            try:
                return PlaneView(anchors, img[:4], camera=camera_model)
            except PropModelError:
                continue
        return None

    def pixels_to_plane(
        self, pixels_xy: np.ndarray, camera_name: str = "", camera_model: Cam = None
    ) -> np.ndarray | None:
        arr = np.atleast_2d(np.asarray(pixels_xy, dtype=np.float64))
        if (pv := self.plane_view_for(camera_name, camera_model)) is not None:
            out = np.full((len(arr), 2), np.nan, dtype=np.float64)
            for i, (px, py) in enumerate(arr):
                if math.isfinite(px) and math.isfinite(py):
                    if (uv := pv.plane(float(px), float(py))) is not None:
                        out[i] = uv
            return out
        if (basis := self._two_click_basis(camera_name)) is None:
            return None
        p0, e_u, e_v, scale = basis
        rel = arr - p0[None, :]
        return np.column_stack([(rel @ e_u) * scale, (rel @ e_v) * scale])

    def zones(self) -> tuple[ArenaZone, ...]:
        return _ash.build_zones(self, *self._dims(), ArenaZone)

    def _time_origin(self, times_s: np.ndarray | None = None, ref_t0: float | None = None) -> float:
        st = self.param("start_time_s", 0.0)
        if st > 0.0:
            return st
        if ref_t0 is not None and math.isfinite(ref_t0):
            return float(ref_t0)
        if times_s is not None:
            fin = times_s[np.isfinite(times_s)]
            if len(fin) > 0:
                return float(fin[0])
        return 0.0

    def rotarod_kinematics(self, times_s: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        t_arr = np.asarray(times_s, dtype=np.float64)
        t0 = self._time_origin(t_arr)
        dt = np.maximum(0.0, t_arr - t0)
        raw = np.maximum(0.0, self.param("rpm_0", 4.0) + self.param("accel_rpm_s", 0.2) * dt)
        rpm = np.where(np.isfinite(t_arr), raw, np.nan)
        return rpm, (rpm / 60.0) * (math.tau * self._dims()[2])

    def pendulum_kinematics(self, times_s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return ``(angle_deg, angular_velocity_deg_s, bob_speed)`` for pendulum arenas."""
        t_arr = np.asarray(times_s, dtype=np.float64)
        t0 = self._time_origin(t_arr)
        ln = self._dims()[1]
        g = 9810.0 * unit_scale(self.units)
        freq = self.param("freq_hz", 0.0)
        omega = math.tau * freq if freq > 0.0 else math.sqrt(g / max(ln, 1e-6))
        amp = math.radians(self.param("amplitude_deg", 30.0))
        ph0 = math.radians(self.param("phase_deg", 0.0))
        fin = np.isfinite(t_arr)
        ph = np.where(fin, np.mod(omega * (t_arr - t0) + ph0, math.tau), np.nan)
        theta = amp * np.cos(ph)
        dtheta = -amp * omega * np.sin(ph)
        return np.degrees(theta), np.degrees(dtheta), np.abs(dtheta) * ln

    def dynamic_point_uvw(self, time_s: float, *, ref_t0: float | None = None) -> Vec3 | None:
        if not math.isfinite(time_s):
            return None
        _w, ln, radius = self._dims()
        dt = time_s - self._time_origin(ref_t0=ref_t0)
        if self.shape == "rotarod":
            dp = max(0.0, dt)
            turns = (
                self.param("rpm_0", 4.0) * dp + 0.5 * self.param("accel_rpm_s", 0.2) * dp * dp
            ) / 60.0
            ang = (math.tau * (turns % 1.0)) % math.tau
            return (0.5 * ln, radius * math.cos(ang), radius * math.sin(ang))
        if self.shape == "pendulum":
            g = 9810.0 * unit_scale(self.units)
            freq = self.param("freq_hz", 0.0)
            omega = math.tau * freq if freq > 0.0 else math.sqrt(g / max(ln, 1e-6))
            amp = math.radians(self.param("amplitude_deg", 30.0))
            ph = (omega * dt + math.radians(self.param("phase_deg", 0.0))) % math.tau
            theta = amp * math.cos(ph)
            return (ln * math.sin(theta), ln * math.cos(theta), 0.0)
        return None

    def wireframe_3d(self, time_s: float = 0.0, *, ref_t0: float | None = None) -> Wire3D:
        if (f := self._frame_3d()) is None:
            return ()
        out: list[tuple[tuple[Point3, ...], bool]] = []
        for pts_uvw, solid in _ash.build_local_wire(self, *self._dims(), time_s, ref_t0):
            pts3 = tuple(
                (
                    float((pt := f[0] + u * f[1] + v * f[2] + wz * f[3])[0]),
                    float(pt[1]),
                    float(pt[2]),
                )
                for u, v, wz in pts_uvw
            )
            out.append((pts3, solid))
        return tuple(out)

    def plane_to_pixel(
        self, u: float, v: float, camera_name: str, camera_model: Cam = None, w: float = 0.0
    ) -> Pair2 | None:
        if camera_model is not None and (pt3 := self.plane_to_3d(u, v, w)) is not None:
            return _project_pt3(camera_model, pt3)
        if self.camera and camera_name and camera_name != self.camera:
            if not any(c.camera == camera_name for c in self.clicks):
                return None
        if (pv := self.plane_view_for(camera_name, camera_model)) is not None:
            return pv.pixel(u, v)
        if (basis := self._two_click_basis(camera_name)) is None:
            return None
        p0, e_u, e_v, scale = basis
        pt = p0 + (u * e_u + v * e_v) / scale
        return (float(pt[0]), float(pt[1]))

    def wireframe_2d(
        self,
        camera_name: str,
        camera_model: Cam = None,
        time_s: float = 0.0,
        *,
        ref_t0: float | None = None,
    ) -> Wire2D:
        """Project arena wireframe into *camera_name* as ``(polyline_2d, is_solid)``."""
        out: list[tuple[tuple[Pair2, ...], bool]] = []
        use_3d = self.has_3d() and camera_model is not None
        for pts_uvw, solid in _ash.build_local_wire(self, *self._dims(), time_s, ref_t0):
            if not use_3d and any(abs(pt[2]) > 1e-6 for pt in pts_uvw) and self.shape != "rotarod":
                continue
            seg: list[Pair2] = []
            for u, v, wz in pts_uvw:
                u_eff = u + 0.32 * wz if (not use_3d and self.shape == "rotarod") else u
                px = self.plane_to_pixel(
                    u_eff, v, camera_name, camera_model, w=wz if use_3d else 0.0
                )
                if px is not None:
                    seg.append(px)
                else:
                    if len(seg) >= 2:
                        out.append((tuple(seg), solid))
                    seg = []
            if len(seg) >= 2:
                out.append((tuple(seg), solid))
        return tuple(out)


def triangulate_arena_clicks(
    grouped_clicks: Sequence[Sequence[StepClick]], cameras: Mapping[str, CameraModel]
) -> tuple[Point3, ...]:
    """Triangulate ordered multi-camera anchor click groups into ``points_3d``."""
    solved: list[Point3] = []
    for group in grouped_clicks:
        views = [(cameras[c.camera], (c.x, c.y)) for c in group if c.camera in cameras]
        if len(views) < 2:
            continue
        try:
            xyz, error = triangulate(views)
        except CalibrationError:
            continue
        ok_z = all(float((c.rotation_matrix() @ xyz + c.translation)[2]) > 0.0 for c, _ in views)
        if error <= 50.0 and np.isfinite(xyz).all() and ok_z:
            solved.append((float(xyz[0]), float(xyz[1]), float(xyz[2])))
    return tuple(solved)
