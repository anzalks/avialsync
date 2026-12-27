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

from avialsync.core.calibration import CameraModel, triangulate
from avialsync.core.errors import CalibrationError, PropModelError
from avialsync.core.plane_view import PlaneView
from avialsync.core.prop_context import PropContext

if TYPE_CHECKING:
    from avialsync.core.physical_props import Point3, StepClick

    Wire3D = tuple[tuple[tuple[Point3, ...], bool], ...]

Pair2 = tuple[float, float]
Vec3 = tuple[float, float, float]
Cam = CameraModel | None
Wire2D = tuple[tuple[tuple[Pair2, ...], bool], ...]

ARENA_SHAPE_LABELS: dict[str, str] = {
    "open_field_box": "Open-field / Skinner box",
    "circular_arena": "Circular open-field",
    "y_maze": "Y-maze",
    "t_maze": "T-maze",
    "plus_maze": "Elevated plus / cross maze",
    "radial_arm": "Radial-arm maze",
    "barnes": "Barnes circular holeboard",
    "water_maze": "Morris water maze",
    "beam": "Balance / narrow beam",
    "rotarod": "Accelerating rotarod",
    "zone_object": "Novel-object / zone marker",
    "pendulum": "Pendulum / looming target",
}
ARENA_SHAPES: tuple[str, ...] = tuple(ARENA_SHAPE_LABELS)
_MAZE_SHAPES = ("y_maze", "t_maze", "plus_maze", "radial_arm")
_CIRC_SHAPES = ("circular_arena", "barnes", "water_maze")
_CENTERED = frozenset(ARENA_SHAPES) - {"open_field_box", "beam", "rotarod", "pendulum"}
_DEFAULT_L = {"beam": 800.0, "rotarod": 300.0, "pendulum": 200.0}
_DEFAULT_R = {"water_maze": 600.0, "barnes": 450.0, "rotarod": 30.0, "zone_object": 40.0}
_FIXED_ANGLES: dict[str, tuple[float, ...]] = {
    "y_maze": (0.0, 2.0 * math.pi / 3.0, 4.0 * math.pi / 3.0),
    "t_maze": (-0.5 * math.pi, 0.0, math.pi),
    "plus_maze": (0.0, 0.5 * math.pi, math.pi, 1.5 * math.pi),
}


def arena_expected_clicks(shape: str) -> int:
    """Recommended click count for 1-camera or multi-camera placement of *shape*."""
    return 2 if shape in ("beam", "rotarod", "pendulum") else 4


@dataclass(frozen=True)
class ArenaZone:
    """Named 2D polygon zone in metric arena-plane coordinates ``(u, v)``."""

    zone_id: str
    label: str
    polygon: tuple[Pair2, ...]

    def __post_init__(self) -> None:
        if not self.zone_id or not self.label or len(self.polygon) < 3:
            raise PropModelError("An arena zone needs an id, label, and >= 3 vertices.")
        if any(len(p) != 2 or not all(map(math.isfinite, p)) for p in self.polygon):
            raise PropModelError("Arena zone polygon coordinates must be finite 2D pairs.")

    def centroid(self) -> Pair2:
        """Arithmetic vertex mean of the zone polygon in ``(u, v)`` coordinates."""
        arr = np.asarray(self.polygon, dtype=np.float64)
        return (float(np.mean(arr[:, 0])), float(np.mean(arr[:, 1])))


def _rect_poly(u0: float, v0: float, u1: float, v1: float) -> tuple[Pair2, ...]:
    return ((u0, v0), (u1, v0), (u1, v1), (u0, v1))


def _lift_closed(poly: Sequence[Pair2], z: float = 0.0) -> tuple[Vec3, ...]:
    return tuple((u, v, z) for u, v in (*poly, poly[0]))


def _circle_poly(cu: float, cv: float, rad: float, steps: int = 32) -> tuple[Pair2, ...]:
    ang = np.linspace(0.0, 2.0 * math.pi, max(8, steps), endpoint=False)
    return tuple((float(cu + rad * math.cos(a)), float(cv + rad * math.sin(a))) for a in ang)


def _arm_rect(angle: float, r0: float, r1: float, width: float) -> tuple[Pair2, ...]:
    ca, sa, hw = math.cos(angle), math.sin(angle), 0.5 * width
    px, py = -sa * hw, ca * hw
    p0, p1 = (r0 * ca - px, r0 * sa - py), (r1 * ca - px, r1 * sa - py)
    return (p0, p1, (r1 * ca + px, r1 * sa + py), (r0 * ca + px, r0 * sa + py))


def _fit_2d_circle(xy: np.ndarray) -> tuple[np.ndarray, float]:
    design = np.column_stack([2.0 * xy[:, 0], 2.0 * xy[:, 1], np.ones(len(xy))])
    if np.linalg.matrix_rank(design) < 3:
        c = np.mean(xy, axis=0)
        return c, max(1.0, float(np.mean(np.linalg.norm(xy - c, axis=1))))
    sol, *_ = np.linalg.lstsq(design, xy[:, 0] ** 2 + xy[:, 1] ** 2, rcond=None)
    rad = math.sqrt(max(1e-6, float(sol[2] + sol[0] ** 2 + sol[1] ** 2)))
    return np.array([sol[0], sol[1]], dtype=np.float64), rad


def _build_zones(arena: ArenaProp, w: float, ln: float, r: float) -> tuple[ArenaZone, ...]:
    bf, s = min(0.45, max(0.05, arena.param("border_fraction", 0.2))), arena.shape
    if s == "open_field_box":
        u0, u1, v0, v1 = bf * w, (1.0 - bf) * w, bf * ln, (1.0 - bf) * ln
        outer, inner = _rect_poly(0.0, 0.0, w, ln), _rect_poly(u0, v0, u1, v1)
        ring = (*outer, outer[0], (u0, v0), (u0, v1), (u1, v1), (u1, v0), (u0, v0))
        bxs = ((0.0, 0.0, u0, v0), (u1, 0.0, w, v0), (u1, v1, w, ln), (0.0, v1, u0, ln))
        cs = [ArenaZone(f"corner_{i}", f"Corner {i}", _rect_poly(*b)) for i, b in enumerate(bxs, 1)]
        return (ArenaZone("center", "Center", inner), ArenaZone("border", "Border", ring), *cs)
    if s == "circular_arena":
        ri, out = r * (1.0 - bf), _circle_poly(0.0, 0.0, r, 32)
        inn = tuple(reversed(_circle_poly(0.0, 0.0, ri, 32)))
        ann = (*out, out[0], inn[0], *inn, inn[0], out[0])
        cz = ArenaZone("center", "Center", _circle_poly(0.0, 0.0, ri))
        return (cz, ArenaZone("rim", "Rim", ann))
    if s in _MAZE_SHAPES:
        hr, aw = max(5.0, arena.param("hub_radius", 50.0)), max(5.0, arena.param("arm_width", 50.0))
        r1 = hr + max(10.0, arena.param("arm_length", 200.0))
        k = max(3, int(round(arena.param("arm_count", 8.0))))
        angs = _FIXED_ANGLES.get(s) or tuple(2.0 * math.pi * i / k for i in range(k))
        arms = [
            ArenaZone(f"arm_{i}", f"Arm {i}", _arm_rect(a, hr, r1, aw))
            for i, a in enumerate(angs, 1)
        ]
        return (ArenaZone("hub", "Central hub", _circle_poly(0.0, 0.0, hr, 24)), *arms)
    if s == "barnes":
        cnt = max(3, int(round(arena.param("hole_count", 20.0))))
        hr = max(2.0, arena.param("hole_radius", max(10.0, 0.06 * r)))
        rr = max(hr, arena.param("hole_ring_radius", 0.85 * r))
        tgt = int(round(arena.param("target_hole_index", 0.0))) % cnt
        hs = []
        for i in range(cnt):
            a = 2.0 * math.pi * i / cnt
            poly = _circle_poly(rr * math.cos(a), rr * math.sin(a), hr, 16)
            hs.append(ArenaZone(f"hole_{i + 1}", f"Hole {i + 1}", poly))
        return (*hs, ArenaZone("target_hole", f"Target hole ({tgt + 1})", hs[tgt].polygon))
    if s == "water_maze":
        pu, pv = arena.param("platform_u", 0.4 * r), arena.param("platform_v", 0.4 * r)
        pr = max(5.0, arena.param("platform_radius", max(15.0, 0.08 * r)))
        pool = ArenaZone("pool", "Pool", _circle_poly(0.0, 0.0, r, 48))
        return (pool, ArenaZone("platform", "Hidden platform", _circle_poly(pu, pv, pr, 24)))
    if s == "zone_object":
        mr = r + max(0.0, arena.param("interaction_margin", 30.0))
        return (ArenaZone("object_zone", "Object zone", _circle_poly(0.0, 0.0, mr, 24)),)
    if s == "beam":
        return (ArenaZone("deck", "Beam deck", _rect_poly(0.0, -0.5 * w, ln, 0.5 * w)),)
    if s == "rotarod":
        return (ArenaZone("rod", "Rotarod drum", _rect_poly(0.0, -r, ln, r)),)
    return (ArenaZone("sweep_zone", "Pendulum sweep", _rect_poly(-ln, -0.2 * ln, ln, ln)),)


WireSeg = tuple[tuple[Vec3, ...], bool]


def _local_wire(arena: ArenaProp, w: float, ln: float, r: float, t_s: float) -> list[WireSeg]:
    wh, s = max(0.0, arena.param("wall_height", 0.0)), arena.shape
    if s == "open_field_box":
        b2 = _rect_poly(0.0, 0.0, w, ln)
        out: list[WireSeg] = [(_lift_closed(b2, 0.0), True)]
        if wh > 0.0:
            out.append((_lift_closed(b2, wh), True))
            out.extend((((u, v, 0.0), (u, v, wh)), True) for u, v in b2)
        return [*out, (_lift_closed(arena.zones()[0].polygon, 0.0), False)]
    if s in ("circular_arena", "barnes", "water_maze", "zone_object"):
        rim = _circle_poly(0.0, 0.0, r, 48)
        out = [(_lift_closed(rim, 0.0), True)]
        if wh > 0.0:
            out.append((_lift_closed(rim, wh), True))
        skip = ("rim", "pool")
        sub = ((_lift_closed(z.polygon), False) for z in arena.zones() if z.zone_id not in skip)
        return [*out, *sub]
    if s in _MAZE_SHAPES:
        return [(_lift_closed(z.polygon, 0.0), z.zone_id != "hub") for z in arena.zones()]
    if s == "beam":
        hw, fd = 0.5 * w, max(1.0, arena.param("fault_drop", 15.0))
        e1 = (((0.0, -hw, -fd), (ln, -hw, -fd)), False)
        e2 = (((0.0, hw, -fd), (ln, hw, -fd)), False)
        return [(_lift_closed(_rect_poly(0.0, -hw, ln, hw), 0.0), True), e1, e2]
    if s == "rotarod":
        angs = np.linspace(0.0, 2.0 * math.pi, 25)
        r0 = tuple((0.0, float(r * math.cos(a)), float(r * math.sin(a))) for a in angs)
        r1 = tuple((ln, float(r * math.cos(a)), float(r * math.sin(a))) for a in angs)
        d = arena.dynamic_point_uvw(t_s) or (0.5 * ln, r, 0.0)
        bar = (((0.0, d[1], d[2]), (ln, d[1], d[2])), True)
        return [(r0, True), (r1, True), bar, (((0.0, 0.0, 0.0), (ln, 0.0, 0.0)), False)]
    d = arena.dynamic_point_uvw(t_s) or (0.0, 0.0, 0.0)
    bob = _circle_poly(d[0], d[1], max(3.0, arena.param("bob_radius", 0.08 * ln)), 16)
    amp = math.radians(arena.param("amplitude_deg", 30.0))
    angs = np.linspace(-amp, amp, 21)
    arc = tuple((ln * math.sin(a), ln * (1.0 - math.cos(a)), 0.0) for a in angs)
    return [(((0.0, ln, 0.0), d), True), (_lift_closed(bob, 0.0), True), (arc, False)]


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
    """Typed behavioural arena, maze, beam, rotarod, object, or pendulum apparatus."""

    name: str
    shape: str
    clicks: tuple[StepClick, ...] = ()
    points_3d: tuple[Point3, ...] = ()
    params: tuple[tuple[str, float], ...] = ()
    units: str = "mm"
    camera: str = ""
    context: PropContext = PropContext()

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

    def param(self, key: str, default: float = 0.0) -> float:
        """Return parameter *key*, or *default* when absent."""
        return dict(self.params).get(key, float(default))

    def has_3d(self) -> bool:
        """Whether this arena carries calibrated 3D world placement."""
        return len(self.points_3d) >= 2

    def _dims(self) -> tuple[float, float, float]:
        pts = np.asarray(self.points_3d, dtype=np.float64) if self.has_3d() else None
        s01 = float(np.linalg.norm(pts[1] - pts[0])) if pts is not None else 0.0
        def_w = 25.0 if self.shape == "beam" else 400.0
        w = self.param("width", s01 if (self.shape == "open_field_box" and s01 > 0) else def_w)
        use_s = self.shape in ("beam", "rotarod", "pendulum") and s01 > 0
        ln = self.param("length", s01 if use_s else _DEFAULT_L.get(self.shape, 400.0))
        if pts is not None and len(pts) >= 3 and self.shape == "open_field_box":
            if self.param("length", 0.0) <= 0.0:
                u_hat = (pts[1] - pts[0]) / max(s01, 1e-9)
                d2 = pts[2] - pts[0]
                perp = float(np.linalg.norm(d2 - float(d2 @ u_hat) * u_hat))
                ln = perp if perp > 1e-6 else ln
        r = self.param("radius", 0.0)
        if r <= 0.0 and pts is not None and len(pts) >= 3 and self.shape in _CIRC_SHAPES:
            _, ax_u, ax_v, _ = self._raw_axes(pts)
            _, r = _fit_2d_circle(np.column_stack([(pts - pts[0]) @ ax_u, (pts - pts[0]) @ ax_v]))
        elif r <= 0.0:
            def_r = _DEFAULT_R.get(self.shape, 250.0)
            r = 0.5 * s01 if (self.shape in _CENTERED and s01 > 0) else def_r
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
            ax_v = (pts[1] - pts[0]) / max(float(np.linalg.norm(pts[1] - pts[0])), 1e-9)
            fb = np.array([1.0, 0.0, 0.0] if abs(float(ax_v[0])) < 0.9 else [0.0, 1.0, 0.0])
            ref = (pts[2] - pts[0]) if len(pts) >= 3 else fb
            lat = ref - float(ref @ ax_v) * ax_v
            ax_u = lat / max(float(np.linalg.norm(lat)), 1e-9)
            return pts[0], ax_u, ax_v, np.cross(ax_u, ax_v)
        base, ax_u, ax_v, ax_w = self._raw_axes(pts)
        if self.shape in _CIRC_SHAPES and len(pts) >= 3:
            c2, _ = _fit_2d_circle(np.column_stack([(pts - base) @ ax_u, (pts - base) @ ax_v]))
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

    def _plane_anchors_2d(self) -> tuple[tuple[Pair2, ...], tuple[Pair2, ...]]:
        w, ln, r = self._dims()
        rects = {
            "open_field_box": (0.0, 0.0, w, ln),
            "beam": (0.0, -0.5 * w, ln, 0.5 * w),
            "rotarod": (0.0, -r, ln, r),
            "pendulum": (-0.5 * ln, 0.0, 0.5 * ln, ln),
        }
        if (box := rects.get(self.shape)) is not None:
            p = _rect_poly(*box)
            return ((p[0], p[1], p[3], p[2]), p)
        sp = self.param("hub_radius", 50.0) + self.param("arm_length", 200.0)
        s = sp if self.shape in _MAZE_SHAPES else r
        a = ((-s, 0.0), (s, 0.0), (0.0, -s), (0.0, s))
        return (a, ((-s, 0.0), (0.0, -s), (s, 0.0), (0.0, s)))

    def _camera_clicks(self, camera_name: str = "") -> list[Pair2]:
        target = camera_name or self.camera
        return [(float(c.x), float(c.y)) for c in self.clicks if not target or c.camera == target]

    def _two_click_basis(self, cam: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, float] | None:
        img = self._camera_clicks(cam)
        if len(img) < 2:
            return None
        p0, vec = np.asarray(img[0]), np.asarray(img[1]) - np.asarray(img[0])
        span = float(np.linalg.norm(vec))
        if span <= 1e-6:
            return None
        e_u = vec / span
        return p0, e_u, np.array([-e_u[1], e_u[0]]), self._dims()[1] / span

    def plane_view_for(self, camera_name: str = "", camera_model: Cam = None) -> PlaneView | None:
        img = self._camera_clicks(camera_name)
        if len(img) < 4:
            return None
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
        u_col, v_col = ((arr - p0[None, :]) @ e_u) * scale, ((arr - p0[None, :]) @ e_v) * scale
        return np.column_stack([-v_col, u_col] if self.shape == "pendulum" else [u_col, v_col])

    def zones(self) -> tuple[ArenaZone, ...]:
        return _build_zones(self, *self._dims())

    def rotarod_kinematics(self, times_s: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        t_arr = np.asarray(times_s, dtype=np.float64)
        dt = np.maximum(0.0, t_arr - self.param("start_time_s", 0.0))
        raw = np.maximum(0.0, self.param("rpm_0", 4.0) + self.param("accel_rpm_s", 0.2) * dt)
        rpm = np.where(np.isfinite(t_arr), raw, np.nan)
        return rpm, (rpm / 60.0) * (2.0 * math.pi * self._dims()[2])

    def dynamic_point_uvw(self, time_s: float) -> Vec3 | None:
        if not math.isfinite(time_s):
            return None
        _w, ln, radius = self._dims()
        dt = time_s - self.param("start_time_s", 0.0)
        if self.shape == "rotarod":
            dp = max(0.0, dt)
            acc = 0.5 * self.param("accel_rpm_s", 0.2) * dp * dp
            ang = 2.0 * math.pi * (self.param("rpm_0", 4.0) * dp + acc) / 60.0
            return (0.5 * ln, radius * math.cos(ang), radius * math.sin(ang))
        if self.shape == "pendulum":
            freq = self.param("freq_hz", 0.0)
            omega = 2.0 * math.pi * freq if freq > 0.0 else math.sqrt(9810.0 / max(ln, 1.0))
            amp = math.radians(self.param("amplitude_deg", 30.0))
            theta = amp * math.cos(omega * dt + math.radians(self.param("phase_deg", 0.0)))
            return (ln * math.sin(theta), ln * (1.0 - math.cos(theta)), 0.0)
        return None

    def wireframe_3d(self, time_s: float = 0.0) -> Wire3D:
        if (f := self._frame_3d()) is None:
            return ()
        out: list[tuple[tuple[Point3, ...], bool]] = []
        for pts_uvw, solid in _local_wire(self, *self._dims(), time_s):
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
        pt = p0 + ((v * e_u - u * e_v) if self.shape == "pendulum" else (u * e_u + v * e_v)) / scale
        return (float(pt[0]), float(pt[1]))

    def wireframe_2d(
        self, camera_name: str, camera_model: Cam = None, time_s: float = 0.0
    ) -> Wire2D:
        """Project arena wireframe into *camera_name* as ``(polyline_2d, is_solid)``."""
        out: list[tuple[tuple[Pair2, ...], bool]] = []
        use_3d = self.has_3d() and camera_model is not None
        for pts_uvw, solid in _local_wire(self, *self._dims(), time_s):
            if not use_3d and any(abs(pt[2]) > 1e-6 for pt in pts_uvw) and self.shape != "rotarod":
                continue
            seg: list[Pair2] = []
            for u, v, wz in pts_uvw:
                px = self.plane_to_pixel(u, v, camera_name, camera_model, w=wz if use_3d else 0.0)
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
