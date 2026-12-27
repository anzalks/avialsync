"""Physical animal body form morphometry and metric arena/ROI pose mapping (D-266). Headless."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypeAlias

import numpy as np

from avialsync.core import prop_animal_interactions as _pai
from avialsync.core import roi_calibration as _rc
from avialsync.core.arena_props import ArenaProp
from avialsync.core.calibration import CameraModel
from avialsync.core.physical_props import PhysicalProp, Point3
from avialsync.core.pose import split_channel
from avialsync.core.prop_feature_catalog import sanitize_feature_token as _san
from avialsync.core.prop_tracking_kinematics import finite_gradient
from avialsync.core.roi_calibration import PhysicalROICalibration
from avialsync.core.rois import CircleROI, PolygonROI, RectROI, ROISpec, WellGridROI

__all__ = [
    "PhysicalBodyFormSpec", "PhysicalMappedPoseResult",
    "evaluate_physical_mapped_pose", "infer_body_form_spec",
]  # fmt: skip
Pair2: TypeAlias = tuple[float, float]
CalOpt: TypeAlias = PhysicalROICalibration | None
CamOpt: TypeAlias = CameraModel | None
_ANAT = frozenset(
    "left right l r front rear fore hind back mid tail spine head eye ear wing "
    "paw leg fin swim center centre body upper lower".split()
)
_RODENT_SLOTS = (
    ("snout", "nose", "rostrum", "beak"), ("head", "forehead", "crown"),
    ("neck", "nape", "head_base", "headbase"), ("shoulder", "withers"),
    ("spine", "mid_back", "midback", "back", "torso", "centroid", "center", "body"),
    ("hip", "pelvis"), ("tail_base", "tailbase", "rump"),
)  # fmt: skip
_FISH_SLOTS = (("rostrum", "snout", "nose"), ("head",), ("swim_bladder", "bladder"))
_FLY_SLOTS = (("proboscis", "head"), ("thorax", "centroid", "body"), ("abdomen", "tail"))
_NUM_RE = re.compile(r"(?:^|_)(tail|spine)_?(\d+)$")
_L_RE = re.compile(r"(^|[_\-:])(left|l)([_\-:]|$)")
_R_RE = re.compile(r"(^|[_\-:])(right|r)([_\-:]|$)")


def _circ_xy(cx: float, cy: float, rad: float, n: int) -> np.ndarray:
    ts = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    return np.column_stack([cx + rad * np.cos(ts), cy + rad * np.sin(ts)])


@dataclass(frozen=True, slots=True)
class PhysicalBodyFormSpec:
    """Anatomical landmarks defining an animal's physical spine, heading, width, and limbs."""

    spine_chain: tuple[str, ...] = ()
    head_pair: tuple[str, str] | None = None
    width_pair: tuple[str, str] | None = None
    limb_pairs: tuple[tuple[str, str], ...] = ()


def _animal_landmarks(
    names: Sequence[str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    groups: dict[str, list[tuple[str, str]]] = {}
    for orig in names:
        low = orig.strip().lower()
        if (m := re.match(r"^([a-z0-9]+)[_:\-](.+)$", low)) and m.group(1) not in _ANAT:
            groups.setdefault(m.group(1), []).append((orig, m.group(2)))
    pick_g = groups and (len(groups) >= 2 or len(next(iter(groups.values()))) == len(names))
    items = max(groups.values(), key=len) if pick_g else [(o, o.strip().lower()) for o in names]
    lefts, rights = dict[str, str](), dict[str, str]()
    for orig, low in items:
        if _L_RE.search(low):
            lefts.setdefault(_L_RE.sub("_", low).strip("_-:"), orig)
        elif _R_RE.search(low):
            rights.setdefault(_R_RE.sub("_", low).strip("_-:"), orig)
    return items, [(st, lefts[st], rights[st]) for st in lefts if st in rights]


def infer_body_form_spec(bodypart_names: Sequence[str]) -> PhysicalBodyFormSpec:
    """Auto-detect rodent, zebrafish, fly, or single-point body form from *bodypart_names*."""
    if not bodypart_names:
        return PhysicalBodyFormSpec()
    items, pairs = _animal_landmarks(bodypart_names)
    lows = [lw for _, lw in items]
    t_n = sorted((int(m[2]), o) for o, lw in items if (m := _NUM_RE.search(lw)) and m[1] == "tail")
    s_n = sorted((int(m[2]), o) for o, lw in items if (m := _NUM_RE.search(lw)) and m[1] == "spine")
    has_pe = any(any(k in lw for k in ("paw", "ear", "foot", "hand")) for lw in lows)
    is_fish = any("bladder" in lw for lw in lows) or (len(t_n) >= 2 and not has_pe)
    is_fly = not is_fish and any(any(k in lw for k in ("thorax", "abdomen", "wing")) for lw in lows)
    used, chain = set[str](), list[str]()

    def _add(nms: Sequence[str]) -> None:
        chain.extend(nm for nm in nms if nm not in used)
        used.update(nms)

    def _tok(tokens: Sequence[str]) -> None:
        for tok in tokens:
            for orig, low in items:
                if orig not in used and not (_L_RE.search(low) or _R_RE.search(low)):
                    if low == tok or tok in re.split(r"[_\-:]", low) or low.endswith(tok):
                        return _add((orig,))

    for i_s, sl in enumerate(_FISH_SLOTS if is_fish else (_FLY_SLOTS if is_fly else _RODENT_SLOTS)):
        use_sn = not is_fish and not is_fly and i_s == 4 and len(s_n) >= 2
        _add([o for _, o in s_n]) if use_sn else _tok(sl)
    if is_fish:
        _add([o for _, o in t_n])
        _tok(("tail_tip", "tailtip", "caudal"))
    elif not is_fly and len(chain) < 2:
        _tok(("tail",))
    if not chain:
        chain.append(items[0][0])
    w_keys = ("flank", "side", "rib", "hip", "shoulder", "wing", "eye", "ear")
    l_keys = ("paw", "foot", "hand", "limb", "leg", "ankle", "wrist", "fin")
    width_p = next(((lp, rp) for wk in w_keys for st, lp, rp in pairs if wk in st), None)
    limbs = tuple((lp, rp) for st, lp, rp in pairs if any(lk in st for lk in l_keys))
    hp = (chain[1], chain[0]) if len(chain) >= 2 else None
    return PhysicalBodyFormSpec(tuple(chain), hp, width_p, limbs)


def _split_runs(pts: np.ndarray) -> list[np.ndarray]:
    fin = np.all(np.isfinite(pts), axis=1)
    idx = np.flatnonzero(np.diff(np.concatenate([[False], fin, [False]])))
    return [pts[s:e] for s, e in idx.reshape(-1, 2) if (e - s) >= 2]


def _skeleton_polylines(
    mapped: Mapping[str, np.ndarray], spec: PhysicalBodyFormSpec, row: int
) -> list[tuple[tuple[Point3, ...], bool]]:
    sp_l = [mapped[n][row] if n in mapped else (math.nan,) * 3 for n in spec.spine_chain]
    sp = np.asarray(sp_l, dtype=np.float64).reshape(-1, 3)
    out = [(tuple(_rc._f3(p) for p in r), True) for r in _split_runs(sp)]
    s_fin = [_rc._f3(p) for p in sp if np.all(np.isfinite(p))]
    for lp, rp in spec.limb_pairs:
        if lp in mapped and rp in mapped:
            pl, pr = mapped[lp][row], mapped[rp][row]
            if np.all(np.isfinite(pl)) and np.all(np.isfinite(pr)):
                vl, vr = _rc._f3(pl), _rc._f3(pr)
                mx, my = 0.5 * (vl[0] + vr[0]), 0.5 * (vl[1] + vr[1])
                anc = min(s_fin, key=lambda s: (s[0] - mx) ** 2 + (s[1] - my) ** 2, default=None)
                out.append(((vl, anc, vr) if anc is not None else (vl, vr), True))
    return out


@dataclass(frozen=True)
class PhysicalMappedPoseResult:
    """Evaluated physical 3D pose tracks, speeds, body-form morphometry, and spatial zones."""

    frame_indices: np.ndarray
    times_s: np.ndarray
    units: str
    mapped_points: dict[str, np.ndarray]
    part_speeds: dict[str, np.ndarray]
    form_channels: dict[str, np.ndarray]
    form_units: dict[str, str]
    zone_names: tuple[str, ...] = ()
    form_spec: PhysicalBodyFormSpec | None = None

    def form_wireframe_3d(self, row_index: int) -> tuple[tuple[tuple[Point3, ...], bool], ...]:
        """Return ``(polyline_3d, is_solid)`` skeleton + dashed physical body-ellipse."""
        if not (0 <= row_index < len(self.frame_indices)):
            return ()
        spec = self.form_spec or infer_body_form_spec(list(self.mapped_points))
        out, fc = _skeleton_polylines(self.mapped_points, spec, row_index), self.form_channels
        ks = (
            "center_of_mass_x", "center_of_mass_y", "center_of_mass_z",
            "heading_arena_deg", "body_length", "body_width",
        )  # fmt: skip
        cx, cy, cz_r, hd, bl, bw = (float(fc[k][row_index]) if k in fc else math.nan for k in ks)
        if not (math.isfinite(cx) and math.isfinite(cy)):
            return tuple(out)
        cz = cz_r if math.isfinite(cz_r) else 0.0
        ca, sa = math.cos(ang := math.radians(hd) if math.isfinite(hd) else 0.0), math.sin(ang)
        a_ax = 0.5 * bl if (math.isfinite(bl) and bl > 1e-6) else 10.0
        b_ax = 0.5 * bw if (math.isfinite(bw) and bw > 1e-6) else 0.35 * a_ax
        ts = np.linspace(0.0, 2.0 * math.pi, 25)
        rx = cx + a_ax * np.cos(ts) * ca - b_ax * np.sin(ts) * sa
        ry = cy + a_ax * np.cos(ts) * sa + b_ax * np.sin(ts) * ca
        ring = tuple((float(x), float(y), float(cz)) for x, y in zip(rx, ry, strict=True))
        out.append((ring, False))
        if math.isfinite(hd):
            out.append((((cx, cy, cz), (cx + 0.75 * a_ax * ca, cy + 0.75 * a_ax * sa, cz)), True))
        return tuple(out)

    def form_wireframe_2d(
        self, row_index: int, calib: CalOpt = None, camera_model: CamOpt = None
    ) -> tuple[tuple[tuple[Pair2, ...], bool], ...]:
        """Project physical body skeleton, envelope ellipse, and heading onto 2D camera pixels."""
        out: list[tuple[tuple[Pair2, ...], bool]] = []
        for poly3, solid in self.form_wireframe_3d(row_index):
            pts3 = np.asarray(poly3, dtype=np.float64)
            if calib is not None and calib.mode != "arena_frame_3d":
                px = _rc.map_physical_to_pixels(calib, pts3, camera_model=camera_model)
            elif (cm := camera_model) is not None:
                px = np.full((len(pts3), 2), np.nan)
                if np.any(ok := (pts3 @ cm.rotation_matrix().T + cm.translation)[:, 2] > 1e-6):
                    px[ok] = cm.project(pts3[ok])
            else:
                px = pts3[:, :2]
            out.extend((tuple((float(x), float(y)) for x, y in r), solid) for r in _split_runs(px))
        return tuple(out)


def _map_raw_tracks(
    n_rows: int, raw: Mapping[str, np.ndarray], cal: CalOpt, arena: ArenaProp | None, cam: CamOpt
) -> tuple[str, dict[str, np.ndarray]]:
    smp = np.asarray(next(iter(raw.values()), np.empty((0, 3))))
    in_3d = smp.ndim == 2 and smp.shape[1] >= 3 and (cal is None or cal.mode == "arena_frame_3d")
    units = cal.units if cal else (arena.units if arena else ("mm" if in_3d else "px"))
    heights, mapped = (dict(cal.part_heights) if cal is not None else {}), {}
    for part, item in raw.items():
        arr = np.atleast_2d(np.asarray(item, float)) if np.size(item) else np.empty((0, 2))
        if len(arr) != n_rows:
            pad = np.full((n_rows, max(2, arr.shape[1])), np.nan)
            pad[: min(n_rows, len(arr)), : arr.shape[1]] = arr[: min(n_rows, len(arr))]
            arr = pad
        if arr.shape[1] == 2 or (cal is not None and cal.mode != "arena_frame_3d"):
            xy, hz = arr[:, :2], float(heights.get(part, 0.0))
            if cal is not None:
                xyz = _rc.map_pixels_to_physical(cal, xy, height_z=hz, camera_model=cam)
            elif arena and (uv := arena.pixels_to_plane(xy, camera_model=cam)) is not None:
                xyz = np.column_stack([uv, np.where(np.isfinite(uv[:, 0]), 0.0, np.nan)])
            else:
                xyz = np.column_stack([xy, np.where(np.isfinite(xy).all(1), 0.0, np.nan)])
        elif cal is not None and cal.rigid_3d_transform is not None:
            xyz = _rc.map_3d_to_arena(cal, arr[:, :3])
        elif arena is not None and (uvw := arena.world_to_plane(arr[:, :3])) is not None:
            xyz = uvw
        else:
            xyz = arr[:, :3].copy()
        mapped[part] = np.asarray(xyz, dtype=np.float64)
    return units, mapped


def _heading_and_omega(
    n_rows: int, mapped: Mapping[str, np.ndarray], spec: PhysicalBodyFormSpec,
    cvx: np.ndarray, cvy: np.ndarray, times_s: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:  # fmt: skip
    hx, hy, sc = np.full(n_rows, np.nan), np.full(n_rows, np.nan), spec.spine_chain
    if spec.head_pair is not None and spec.head_pair[0] in mapped and spec.head_pair[1] in mapped:
        a_n, b_n = spec.head_pair
        pa, pb = mapped[a_n], mapped[b_n]
        if _L_RE.search(a_n.lower()) and _R_RE.search(b_n.lower()) and sc and sc[0] in mapped:
            vec = mapped[sc[0]] - 0.5 * (pa + pb)
        else:
            vec = (pa - pb) if (sc and a_n == sc[0] and b_n != sc[0]) else (pb - pa)
        ok = np.all(np.isfinite(vec[:, :2]), axis=1) & (np.hypot(vec[:, 0], vec[:, 1]) > 1e-9)
        hx[ok], hy[ok] = vec[ok, 0], vec[ok, 1]
    if len(sc) >= 2 and sc[0] in mapped and sc[-1] in mapped:
        sv = mapped[sc[0]] - mapped[sc[-1]]
        ms = (
            ~np.isfinite(hx) & np.isfinite(sv[:, :2]).all(1) & (np.hypot(sv[:, 0], sv[:, 1]) > 1e-9)
        )
        hx[ms], hy[ms] = sv[ms, 0], sv[ms, 1]
    mv = ~np.isfinite(hx) & np.isfinite(cvx) & np.isfinite(cvy) & (np.hypot(cvx, cvy) > 1e-6)
    hx[mv], hy[mv] = cvx[mv], cvy[mv]
    ok_h, hd = np.isfinite(hx) & np.isfinite(hy), np.full(n_rows, np.nan)
    hd[ok_h] = np.degrees(np.arctan2(hy[ok_h], hx[ok_h]))
    unw, rad = np.full(n_rows, np.nan), np.radians(hd)
    for s0, s1 in np.flatnonzero(np.diff(np.concatenate([[False], ok_h, [False]]))).reshape(-1, 2):
        unw[s0:s1] = np.unwrap(rad[s0:s1])
    return hd, np.degrees(finite_gradient(unw, times_s))


def _populate_morphometry(
    n_rows: int, units: str, mapped: Mapping[str, np.ndarray], spec: PhysicalBodyFormSpec,
    hd: np.ndarray, chs: dict[str, np.ndarray], cus: dict[str, str],
) -> None:  # fmt: skip
    s_pts = [mapped[p] for p in spec.spine_chain if p in mapped]
    bl, n2t, el, bd = (np.full(n_rows, np.nan) for _ in range(4))
    if len(s_pts) >= 2:
        st = np.stack(s_pts, axis=1)
        if np.any(ok := np.all(np.isfinite(st), axis=(1, 2))):
            df = np.diff(st[ok], axis=1)
            sg = np.linalg.norm(df, axis=2)
            bl_v, nt_v = np.sum(sg, axis=1), np.linalg.norm(st[ok, 0] - st[ok, -1], axis=1)
            bl[ok], n2t[ok] = bl_v, nt_v
            el[ok] = np.where(bl_v > 1e-9, np.clip(nt_v / np.maximum(bl_v, 1e-9), 0.0, 1.0), np.nan)
            if len(s_pts) >= 3:
                up = df[:, :-1] / np.maximum(sg[:, :-1, None], 1e-12)
                un = df[:, 1:] / np.maximum(sg[:, 1:, None], 1e-12)
                dots = np.clip(np.sum(up * un, axis=2), -1.0, 1.0)
                bd[ok] = np.where((sg > 1e-9).all(1), np.degrees(np.arccos(dots)).sum(1), np.nan)
    wd, wp = np.full(n_rows, np.nan), spec.width_pair
    if wp is not None and wp[0] in mapped and wp[1] in mapped:
        dw = mapped[wp[0]] - mapped[wp[1]]
        wd = np.where(np.all(np.isfinite(dw), axis=1), np.linalg.norm(dw, axis=1), np.nan)
    if len(mapped) >= 3 and np.any(~np.isfinite(wd)):
        all_xy = np.stack([v[:, :2] for v in mapped.values()], axis=1)
        for i in np.flatnonzero(~np.isfinite(wd)):
            fi = all_xy[i][np.all(np.isfinite(all_xy[i]), axis=1)]
            if len(fi) >= 3 and math.isfinite(float(hd[i])):
                ang, ctr = math.radians(float(hd[i])), fi - fi.mean(axis=0)
                wd[i] = float(np.ptp(ctr @ np.array([-math.sin(ang), math.cos(ang)])))
                if not math.isfinite(float(bl[i])):
                    bl[i] = float(np.ptp(ctr @ np.array([math.cos(ang), math.sin(ang)])))
    area = np.where(np.isfinite(bl) & np.isfinite(wd), 0.25 * math.pi * bl * wd, np.nan)
    for k, v, u in (
        ("body_length", bl, units), ("nose_to_tail_distance", n2t, units),
        ("elongation_ratio", el, ""), ("spine_bend_deg", bd, "deg"),
        ("body_width", wd, units), ("body_form_area", area, f"{units}^2"),
    ):  # fmt: skip
        chs[k], cus[k] = v, u
    used_s = set[str]()
    for lp, rp in spec.limb_pairs:
        if lp in mapped and rp in mapped:
            stem = _san(_L_RE.sub("_", lp.lower()).strip("_-:")) or "limb"
            used_s.add(tok := stem if stem not in used_s else f"{stem}_{len(used_s) + 1}")
            ch = f"{c}_ch" if split_channel(c := f"stance_width_{tok}") else c
            dl = mapped[lp] - mapped[rp]
            chs[ch] = np.where(np.all(np.isfinite(dl), axis=1), np.linalg.norm(dl, axis=1), np.nan)
            cus[ch] = units


def _roi_polys(roi: ROISpec) -> list[tuple[str, np.ndarray]]:
    tag = _san(roi.label or roi.roi_id) or "zone"
    if isinstance(roi, RectROI):
        x0, x1 = min(roi.x, roi.x + roi.width), max(roi.x, roi.x + roi.width)
        y0, y1 = min(roi.y, roi.y + roi.height), max(roi.y, roi.y + roi.height)
        return [(tag, np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.float64))]
    if isinstance(roi, CircleROI):
        return [(tag, _circ_xy(roi.cx, roi.cy, roi.radius, 32))]
    if isinstance(roi, PolygonROI) and len(roi.vertices) >= 3:
        return [(tag, np.asarray(roi.vertices, dtype=np.float64))]
    if isinstance(roi, WellGridROI):
        return [
            (_san(f"{tag}_{w.label}") or "well", _circ_xy(w.cx, w.cy, w.radius, 24))
            for w in roi.well_circles()
        ]
    return []


def _arena_uv_to_phys(uv: np.ndarray, arena: ArenaProp, calib: CalOpt, cam: CamOpt) -> np.ndarray:
    if calib is not None and calib.mode != "arena_frame_3d" and arena.clicks:
        cid = calib.camera_id or arena.camera
        pxs = [arena.plane_to_pixel(float(u), float(v), cid, cam) for u, v in uv]
        if all(p is not None for p in pxs):
            pa = np.asarray([p for p in pxs if p is not None], dtype=np.float64)
            return _rc.map_pixels_to_physical(calib, pa, camera_model=cam)[:, :2]
    if calib is not None and calib.rigid_3d_transform is not None and arena.has_3d():
        p3 = [arena.plane_to_3d(float(u), float(v), 0.0) for u, v in uv]
        if all(p is not None for p in p3):
            return _rc.map_3d_to_arena(calib, np.asarray([p for p in p3 if p is not None]))[:, :2]
    return uv


def _collect_zones(
    calib: CalOpt, arena: ArenaProp | None, rois: Sequence[ROISpec], cam: CamOpt
) -> tuple[list[tuple[str, tuple[Pair2, ...]]], list[tuple[Pair2, ...]]]:
    zones: list[tuple[str, tuple[Pair2, ...]]] = []
    walls, seen = list[tuple[Pair2, ...]](), set[str]()

    def _add(nm: str, arr: np.ndarray, wall: bool = False, zone: bool = True) -> None:
        fin = arr[np.all(np.isfinite(arr), axis=1)] if len(arr) else arr
        if len(fin) >= 3:
            poly = tuple((float(p[0]), float(p[1])) for p in fin)
            if wall:
                walls.append(poly)
            if zone:
                base = _san(nm) or "zone"
                seen.add(tok := base if base not in seen else f"{base}_{len(seen) + 1}")
                zones.append((tok, poly))

    if arena is not None:
        for az in arena.zones():
            uv = _arena_uv_to_phys(np.asarray(az.polygon, dtype=np.float64), arena, calib, cam)
            _add(az.zone_id, uv, az.zone_id in ("pool", "deck", "rod"))
        w, ln, r = arena._dims()
        is_circ = arena.shape in ("circular_arena", "barnes", "water_maze")
        outer = (
            np.array([[0.0, 0.0], [w, 0.0], [w, ln], [0.0, ln]]) if arena.shape == "open_field_box"
            else (_circ_xy(0.0, 0.0, r, 48) if is_circ else np.empty((0, 2)))
        )  # fmt: skip
        if len(outer) >= 3:
            _add("outer", _arena_uv_to_phys(outer, arena, calib, cam), wall=True, zone=False)
    for roi in rois:
        if roi.role in ("arena", "zone", "operant"):
            for rtag, px_p in _roi_polys(roi):
                if calib is not None and calib.mode != "arena_frame_3d":
                    phys = _rc.map_pixels_to_physical(calib, px_p, camera_model=cam)[:, :2]
                elif arena and (uv_r := arena.pixels_to_plane(px_p, camera_model=cam)) is not None:
                    phys = uv_r
                else:
                    phys = px_p
                _add(rtag, phys, roi.role == "arena")
    if not walls and calib is not None and calib.mode in ("homography_planar", "box_3d_pnp"):
        zm = min((a.world_xyz[2] for a in calib.anchors), default=0.0)
        fl = [a.world_xyz[:2] for a in calib.anchors if abs(a.world_xyz[2] - zm) <= 1e-3]
        _add("floor", np.asarray(fl, dtype=np.float64), wall=True, zone=False)
    return zones, walls


def _populate_spatial(
    com: np.ndarray, units: str, calib: CalOpt, arena: ArenaProp | None,
    rois: Sequence[ROISpec], props: Sequence[PhysicalProp], cam: CamOpt,
    chs: dict[str, np.ndarray], cus: dict[str, str],
) -> tuple[str, ...]:  # fmt: skip
    n, com_xy = len(com), com[:, :2]
    fin_xy = np.all(np.isfinite(com_xy), axis=1)
    zones, walls = _collect_zones(calib, arena, rois, cam)
    active, best_a, z_names = np.where(fin_xy, 0.0, np.nan), np.full(n, np.inf), list[str]()
    for idx1, (ztok, poly) in enumerate(zones, 1):
        z_names.append(ztok)
        occ = np.full(n, np.nan)
        if np.any(fin_xy):
            ins, _ = _pai._winding_and_edge_dist(com_xy[fin_xy], poly)
            occ[fin_xy] = ins.astype(np.float64)
            pa, nxt = np.asarray(poly), np.roll(np.asarray(poly), -1, axis=0)
            ap = max(0.5 * abs(float((pa[:, 0] * nxt[:, 1] - nxt[:, 0] * pa[:, 1]).sum())), 1e-9)
            sel = np.zeros(n, dtype=bool)
            sel[fin_xy] = ins & (ap < best_a[fin_xy])
            active[sel], best_a[sel] = float(idx1), ap
        ch_z = f"{c}_ch" if split_channel(c := f"in_zone_{ztok}") else c
        chs[ch_z], cus[ch_z] = occ, ""
    chs["active_zone_id"], cus["active_zone_id"] = active, ""
    wall_d = np.full(n, np.nan)
    if walls and np.any(fin_xy):
        wd_l = [_pai._winding_and_edge_dist(com_xy[fin_xy], wp)[1] for wp in walls]
        wall_d[fin_xy] = np.min(wd_l, axis=0)
    chs["dist_to_arena_wall"], cus["dist_to_arena_wall"] = wall_d, units
    for prop in props:
        ch_p = f"{c}_ch" if split_channel(c := f"dist_to_{_san(prop.name) or 'prop'}") else c
        loc3, rad = _pai._sample_prop_locus_3d(prop)
        if len(loc3) > 0:
            lu = _rc.map_3d_to_arena(calib, loc3) if (calib and calib.rigid_3d_transform) else loc3
            d_p, _ = _pai._nearest_locus(com, lu, rad)
        elif isinstance(prop, ArenaProp):
            loc2, rad2 = _pai._sample_arena_locus_2d(prop)
            d_p, _ = _pai._nearest_locus(com_xy, _arena_uv_to_phys(loc2, prop, calib, cam), rad2)
        else:
            d_p = np.full(n, np.nan)
        chs[ch_p], cus[ch_p] = d_p, units
    return tuple(z_names)


def evaluate_physical_mapped_pose(
    frame_indices: np.ndarray, times_s: np.ndarray, raw_tracks: Mapping[str, np.ndarray], *,
    calibration: CalOpt = None, arena: ArenaProp | None = None, rois: Sequence[ROISpec] = (),
    props: Sequence[PhysicalProp] = (), form_spec: PhysicalBodyFormSpec | None = None,
    camera_model: CamOpt = None,
) -> PhysicalMappedPoseResult:  # fmt: skip
    """Map 2D or 3D pose tracks into physical coordinates, speeds, body form, and arena zones."""
    frames, times = np.asarray(frame_indices, dtype=np.int64), np.asarray(times_s, dtype=np.float64)
    n_rows = len(times)
    spec = form_spec if form_spec is not None else infer_body_form_spec(list(raw_tracks))
    units, mapped = _map_raw_tracks(n_rows, raw_tracks, calibration, arena, camera_model)
    p_spd = {
        p: np.sqrt(sum(finite_gradient(xyz[:, k], times) ** 2 for k in range(3)))
        for p, xyz in mapped.items()
    }
    com = np.full((n_rows, 3), np.nan)
    if mapped and n_rows > 0:
        st = np.stack(list(mapped.values()), axis=1)
        fp = np.all(np.isfinite(st), axis=2)
        if np.any(ok_c := (cnt := np.sum(fp, axis=1)) > 0):
            com[ok_c] = np.sum(np.where(fp[:, :, None], st, 0.0)[ok_c], axis=1) / cnt[ok_c, None]
    cvx, cvy, cvz = (finite_gradient(com[:, k], times) for k in range(3))
    spd, cum_d = np.sqrt(cvx * cvx + cvy * cvy + cvz * cvz), np.full(n_rows, np.nan)
    if np.any(fin_c := np.all(np.isfinite(com), axis=1)):
        steps = np.zeros(n_rows)
        if n_rows > 1 and np.any(adj := fin_c[1:] & fin_c[:-1]):
            steps[1:][adj] = np.linalg.norm(com[1:][adj] - com[:-1][adj], axis=1)
        cum_d[fin_c] = np.cumsum(steps)[fin_c]
    hd, omg = _heading_and_omega(n_rows, mapped, spec, cvx, cvy, times)
    chs, cus = dict[str, np.ndarray](), dict[str, str]()
    for k, v, u in (
        ("center_of_mass_x", com[:, 0], units), ("center_of_mass_y", com[:, 1], units),
        ("center_of_mass_z", com[:, 2], units), ("animal_speed", spd, f"{units}/s"),
        ("animal_accel", finite_gradient(spd, times), f"{units}/s^2"),
        ("cumulative_distance", cum_d, units),
        ("heading_arena_deg", hd, "deg"), ("angular_velocity_deg_s", omg, "deg/s"),
    ):  # fmt: skip
        chs[k], cus[k] = v, u
    _populate_morphometry(n_rows, units, mapped, spec, hd, chs, cus)
    z_names = _populate_spatial(com, units, calibration, arena, rois, props, camera_model, chs, cus)
    return PhysicalMappedPoseResult(frames, times, units, mapped, p_spd, chs, cus, z_names, spec)
