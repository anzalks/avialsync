"""Headless shape catalog, zone builders, and local wireframes for 14 ArenaProp shapes."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from avialsync.core.arena_props import ArenaProp, ArenaZone

Pair2 = tuple[float, float]
Vec3 = tuple[float, float, float]
WireSeg = tuple[tuple[Vec3, ...], bool]

ARENA_SHAPE_LABELS: dict[str, str] = {
    "open_field_box": "Open-field / Skinner box",
    "circular_arena": "Circular open-field",
    "multi_well": "Multi-well plate",
    "y_maze": "Y-maze",
    "t_maze": "T-maze",
    "plus_maze": "Elevated plus / cross maze",
    "radial_arm": "Radial-arm maze",
    "barnes": "Barnes circular holeboard",
    "water_maze": "Morris water maze",
    "beam": "Balance / narrow beam",
    "rotarod": "Accelerating rotarod",
    "zone_object": "Novel-object / zone marker",
    "operant_lever": "Operant lever / door",
    "pendulum": "Pendulum / looming target",
}
ARENA_SHAPES: tuple[str, ...] = tuple(ARENA_SHAPE_LABELS)
MAZE_SHAPES = ("y_maze", "t_maze", "plus_maze", "radial_arm")
CIRC_SHAPES = ("circular_arena", "barnes", "water_maze")
TWO_CLICK_SHAPES = ("beam", "rotarod", "pendulum", "operant_lever")
_FIXED_ANGLES: dict[str, tuple[float, ...]] = {
    "y_maze": (0.0, 2.0 * math.pi / 3.0, 4.0 * math.pi / 3.0),
    "t_maze": (-0.5 * math.pi, 0.0, math.pi),
}


def unit_scale(units: str) -> float:
    """Scale factor converting default ``mm`` dimensions into *units*."""
    return 0.1 if units == "cm" else (0.001 if units == "m" else 1.0)


def rect_poly(u0: float, v0: float, u1: float, v1: float) -> tuple[Pair2, ...]:
    return ((u0, v0), (u1, v0), (u1, v1), (u0, v1))


def lift_closed(poly: Sequence[Pair2], z: float = 0.0) -> tuple[Vec3, ...]:
    return tuple((u, v, z) for u, v in (*poly, poly[0]))


def circle_poly(cu: float, cv: float, rad: float, steps: int = 32) -> tuple[Pair2, ...]:
    ang = np.linspace(0.0, math.tau, max(8, steps), endpoint=False)
    return tuple((float(cu + rad * math.cos(a)), float(cv + rad * math.sin(a))) for a in ang)


def arm_rect(angle: float, r0: float, r1: float, width: float) -> tuple[Pair2, ...]:
    ca, sa, hw = math.cos(angle), math.sin(angle), 0.5 * width
    px, py = -sa * hw, ca * hw
    p0, p1 = (r0 * ca - px, r0 * sa - py), (r1 * ca - px, r1 * sa - py)
    return (p0, p1, (r1 * ca + px, r1 * sa + py), (r0 * ca + px, r0 * sa + py))


def fit_2d_circle(xy: np.ndarray) -> tuple[np.ndarray, float]:
    design = np.column_stack([2.0 * xy[:, 0], 2.0 * xy[:, 1], np.ones(len(xy))])
    if np.linalg.matrix_rank(design) < 3:
        c = np.mean(xy, axis=0)
        return c, max(1.0, float(np.mean(np.linalg.norm(xy - c, axis=1))))
    sol, *_ = np.linalg.lstsq(design, xy[:, 0] ** 2 + xy[:, 1] ** 2, rcond=None)
    rad = math.sqrt(max(1e-6, float(sol[2] + sol[0] ** 2 + sol[1] ** 2)))
    return np.array([sol[0], sol[1]], dtype=np.float64), rad


def maze_dims(arena: ArenaProp) -> tuple[float, float, float]:
    """Return ``(hub_radius, arm_width, arm_length)`` scaled by units or 3D clicks."""
    us = unit_scale(arena.units)
    hr = max(5.0 * us, arena.param("hub_radius", 50.0 * us))
    aw = max(5.0 * us, arena.param("arm_width", 50.0 * us))
    p_map = dict(arena.params)
    if "arm_length" in p_map and p_map["arm_length"] > 0.0:
        return hr, aw, max(10.0 * us, p_map["arm_length"])
    if arena.has_3d():
        pts = np.asarray(arena.points_3d, dtype=np.float64)
        if arena.shape in ("y_maze", "t_maze"):
            r_tip = float(np.mean(np.linalg.norm(pts[1:] - pts[0], axis=1)))
        else:
            r_tip = float(np.mean(np.linalg.norm(pts - np.mean(pts, axis=0), axis=1)))
        return hr, aw, max(10.0 * us, r_tip - hr)
    return hr, aw, 200.0 * us


def plane_anchors_for(
    arena: ArenaProp, w: float, ln: float, r: float
) -> tuple[tuple[Pair2, ...], ...]:
    """Candidate 4-point 2D plane anchor tuples for :class:`PlaneView`."""
    s = arena.shape
    if s in ("open_field_box", "multi_well"):
        p = rect_poly(0.0, 0.0, w, ln)
        return ((p[0], p[1], p[3], p[2]), p)
    if s == "y_maze":
        hr, _aw, al = maze_dims(arena)
        r1 = hr + al
        c, sn = math.cos(2.0 * math.pi / 3.0), math.sin(2.0 * math.pi / 3.0)
        return (
            ((0.0, 0.0), (r1, 0.0), (r1 * c, r1 * sn), (r1 * c, -r1 * sn)),
            ((0.0, 0.0), (r1, 0.0), (r1 * c, -r1 * sn), (r1 * c, r1 * sn)),
        )
    if s == "t_maze":
        hr, _aw, al = maze_dims(arena)
        r1 = hr + al
        return (((0.0, 0.0), (0.0, -r1), (r1, 0.0), (-r1, 0.0)),)
    if s in ("plus_maze", "radial_arm"):
        hr, _aw, al = maze_dims(arena)
        r1 = hr + al
        return (
            ((r1, 0.0), (0.0, r1), (-r1, 0.0), (0.0, -r1)),
            ((r1, 0.0), (0.0, -r1), (-r1, 0.0), (0.0, r1)),
            ((-r1, 0.0), (r1, 0.0), (0.0, -r1), (0.0, r1)),
        )
    return (
        ((r, 0.0), (0.0, r), (-r, 0.0), (0.0, -r)),
        ((-r, 0.0), (r, 0.0), (0.0, -r), (0.0, r)),
        ((-r, 0.0), (0.0, -r), (r, 0.0), (0.0, r)),
    )


def _maze_or_plate_zones(
    arena: ArenaProp, w: float, ln: float, us: float, zone_cls: type[ArenaZone]
) -> tuple[ArenaZone, ...]:
    s = arena.shape
    if s == "multi_well":
        rows, cols = (
            max(1, int(round(arena.param("rows", 2.0)))),
            max(1, int(round(arena.param("cols", 3.0)))),
        )
        pitch = max(1.0 * us, arena.param("pitch", 36.0 * us))
        px, py = min(pitch, w / cols), min(pitch, ln / rows)
        wr = min(max(0.5 * us, arena.param("well_radius", 0.35 * pitch)), 0.48 * min(px, py))
        u0, v0 = 0.5 * (w - (cols - 1) * px), 0.5 * (ln - (rows - 1) * py)
        return tuple(
            zone_cls(
                f"well_r{ri + 1}_c{ci + 1}",
                f"Well R{ri + 1}C{ci + 1}",
                circle_poly(u0 + ci * px, v0 + ri * py, wr, 20),
            )
            for ri in range(rows)
            for ci in range(cols)
        )
    hr, aw, al = maze_dims(arena)
    r1 = hr + al
    if s == "plus_maze":
        return (
            zone_cls("center", "Center", rect_poly(-hr, -hr, hr, hr)),
            zone_cls("open_arm_1", "Open arm 1", arm_rect(0.0, hr, r1, aw)),
            zone_cls("open_arm_2", "Open arm 2", arm_rect(math.pi, hr, r1, aw)),
            zone_cls("closed_arm_1", "Closed arm 1", arm_rect(0.5 * math.pi, hr, r1, aw)),
            zone_cls("closed_arm_2", "Closed arm 2", arm_rect(1.5 * math.pi, hr, r1, aw)),
        )
    k = max(3, int(round(arena.param("arm_count", 8.0))))
    angs = _FIXED_ANGLES.get(s) or tuple(math.tau * i / k for i in range(k))
    arms = [
        zone_cls(f"arm_{i}", f"Arm {i}", arm_rect(a, hr, r1, aw)) for i, a in enumerate(angs, 1)
    ]
    return (zone_cls("hub", "Central hub", circle_poly(0.0, 0.0, hr, 24)), *arms)


def _circular_or_apparatus_zones(
    arena: ArenaProp, w: float, ln: float, r: float, us: float, zone_cls: type[ArenaZone]
) -> tuple[ArenaZone, ...]:
    s = arena.shape
    if s == "barnes":
        cnt = max(3, int(round(arena.param("hole_count", 20.0))))
        hr = max(2.0 * us, arena.param("hole_radius", max(10.0 * us, 0.06 * r)))
        rr = max(hr, arena.param("hole_ring_radius", 0.85 * r))
        tgt = int(round(arena.param("target_hole_index", arena.param("target_hole", 0.0)))) % cnt
        hs = [
            zone_cls(
                f"hole_{i + 1}",
                f"Hole {i + 1}",
                circle_poly(
                    rr * math.cos(math.tau * i / cnt), rr * math.sin(math.tau * i / cnt), hr, 16
                ),
            )
            for i in range(cnt)
        ]
        return (*hs, zone_cls("target_hole", f"Target hole ({tgt + 1})", hs[tgt].polygon))
    if s == "water_maze":
        pu, pv = arena.param("platform_u", 0.4 * r), arena.param("platform_v", 0.4 * r)
        pr = max(5.0 * us, arena.param("platform_radius", max(15.0 * us, 0.08 * r)))
        return (
            zone_cls("pool", "Pool", circle_poly(0.0, 0.0, r, 48)),
            zone_cls("platform", "Hidden platform", circle_poly(pu, pv, pr, 24)),
        )
    if s == "zone_object":
        mr = r + max(0.0, arena.param("interaction_margin", 30.0 * us))
        return (zone_cls("object_zone", "Object zone", circle_poly(0.0, 0.0, mr, 24)),)
    if s == "beam":
        return (zone_cls("deck", "Beam deck", rect_poly(0.0, -0.5 * w, ln, 0.5 * w)),)
    if s == "rotarod":
        return (zone_cls("rod", "Rotarod drum", rect_poly(0.0, -r, ln, r)),)
    if s == "operant_lever":
        return (
            zone_cls(
                "closed_zone", "Closed position", rect_poly(-0.25 * ln, -0.5 * w, 0.5 * ln, 0.5 * w)
            ),
            zone_cls(
                "open_zone", "Open position", rect_poly(0.5 * ln, -0.5 * w, 1.25 * ln, 0.5 * w)
            ),
        )
    return (zone_cls("sweep_zone", "Pendulum sweep", rect_poly(-ln, -0.2 * ln, ln, 1.2 * ln)),)


def build_zones(
    arena: ArenaProp, w: float, ln: float, r: float, zone_cls: type[ArenaZone]
) -> tuple[ArenaZone, ...]:
    """Construct semantic 2D zones for all 14 arena shapes."""
    us, s = unit_scale(arena.units), arena.shape
    bf = min(0.45, max(0.05, arena.param("border_fraction", 0.2)))
    if s == "open_field_box":
        u0, u1, v0, v1 = bf * w, (1.0 - bf) * w, bf * ln, (1.0 - bf) * ln
        outer, inner = rect_poly(0.0, 0.0, w, ln), rect_poly(u0, v0, u1, v1)
        bxs = ((0.0, 0.0, u0, v0), (u1, 0.0, w, v0), (u1, v1, w, ln), (0.0, v1, u0, ln))
        cs = [zone_cls(f"corner_{i}", f"Corner {i}", rect_poly(*b)) for i, b in enumerate(bxs, 1)]
        return (
            zone_cls("center", "Center", inner),
            zone_cls("border", "Border", outer, (inner,)),
            *cs,
        )
    if s == "circular_arena":
        ri = r * (1.0 - bf)
        out, inn = circle_poly(0.0, 0.0, r, 32), circle_poly(0.0, 0.0, ri, 32)
        return (zone_cls("center", "Center", inn), zone_cls("rim", "Rim", out, (inn,)))
    if s in ("multi_well", *MAZE_SHAPES):
        return _maze_or_plate_zones(arena, w, ln, us, zone_cls)
    return _circular_or_apparatus_zones(arena, w, ln, r, us, zone_cls)


def _dynamic_wire(
    arena: ArenaProp, w: float, ln: float, r: float, t_s: float, ref_t0: float | None, us: float
) -> list[WireSeg]:
    s, hw = arena.shape, 0.5 * w
    if s == "beam":
        fd = max(1.0 * us, arena.param("fault_drop", 15.0 * us))
        return [
            (lift_closed(rect_poly(0.0, -hw, ln, hw), 0.0), True),
            (((0.0, -hw, -fd), (ln, -hw, -fd)), False),
            (((0.0, hw, -fd), (ln, hw, -fd)), False),
        ]
    if s == "rotarod":
        angs = np.linspace(0.0, math.tau, 25)
        r0 = tuple((0.0, float(r * math.cos(a)), float(r * math.sin(a))) for a in angs)
        r1_c = tuple((ln, float(r * math.cos(a)), float(r * math.sin(a))) for a in angs)
        d = arena.dynamic_point_uvw(t_s, ref_t0=ref_t0) or (0.5 * ln, r, 0.0)
        return [
            (r0, True),
            (r1_c, True),
            (((0.0, -r, 0.0), (ln, -r, 0.0)), True),
            (((0.0, r, 0.0), (ln, r, 0.0)), True),
            (((0.0, d[1], d[2]), (ln, d[1], d[2])), True),
            (((0.0, 0.0, 0.0), (ln, 0.0, 0.0)), False),
        ]
    if s == "operant_lever":
        return [
            (((0.0, -hw, 0.0), (0.0, hw, 0.0)), True),
            (((ln, -hw, 0.0), (ln, hw, 0.0)), False),
            (lift_closed(rect_poly(0.0, -hw, ln, hw), 0.0), False),
        ]
    d = arena.dynamic_point_uvw(t_s, ref_t0=ref_t0) or (0.0, ln, 0.0)
    bob = circle_poly(d[0], d[1], max(3.0 * us, arena.param("bob_radius", 0.08 * ln)), 16)
    amp = math.radians(arena.param("amplitude_deg", 30.0))
    arc = tuple((ln * math.sin(a), ln * math.cos(a), 0.0) for a in np.linspace(-amp, amp, 21))
    return [(((0.0, 0.0, 0.0), d), True), (lift_closed(bob, 0.0), True), (arc, False)]


def build_local_wire(
    arena: ArenaProp, w: float, ln: float, r: float, t_s: float, ref_t0: float | None = None
) -> list[WireSeg]:
    """Build local ``(polyline_uvw, is_solid)`` wireframe segments for *arena*."""
    us, wh, s = unit_scale(arena.units), max(0.0, arena.param("wall_height", 0.0)), arena.shape
    if s in ("open_field_box", "multi_well"):
        b2 = rect_poly(0.0, 0.0, w, ln)
        out: list[WireSeg] = [(lift_closed(b2, 0.0), True)]
        if wh > 0.0:
            out.extend(
                [(lift_closed(b2, wh), True), *((((u, v, 0.0), (u, v, wh)), True) for u, v in b2)]
            )
        zs = (arena.zones()[0],) if s == "open_field_box" else arena.zones()
        return [*out, *((lift_closed(z.polygon, 0.0), False) for z in zs)]
    if s in ("circular_arena", "barnes", "water_maze", "zone_object"):
        rim = circle_poly(0.0, 0.0, r, 48)
        out = [(lift_closed(rim, 0.0), True), *([(lift_closed(rim, wh), True)] if wh > 0.0 else [])]
        return [
            *out,
            *(
                (lift_closed(z.polygon, 0.0), False)
                for z in arena.zones()
                if z.zone_id not in ("rim", "pool")
            ),
        ]
    if s == "plus_maze":
        hr, aw, al = maze_dims(arena)
        r1, hw, ew = hr + al, 0.5 * aw, max(0.0, arena.param("wall_height", 150.0 * us))
        out = [(lift_closed(z.polygon, 0.0), z.zone_id != "center") for z in arena.zones()]
        if ew > 0.0:
            for sgn in (1.0, -1.0):
                rail = (
                    (-hw, sgn * hr, ew),
                    (-hw, sgn * r1, ew),
                    (hw, sgn * r1, ew),
                    (hw, sgn * hr, ew),
                )
                out.extend([(rail, True), *((((u, v, 0.0), (u, v, ew)), True) for u, v, _ in rail)])
        return out
    if s in MAZE_SHAPES:
        return [(lift_closed(z.polygon, 0.0), z.zone_id != "hub") for z in arena.zones()]
    return _dynamic_wire(arena, w, ln, r, t_s, ref_t0, us)
