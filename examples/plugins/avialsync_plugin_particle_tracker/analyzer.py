"""Plugin API v2 active video analyzer for classical zero-AI particle tracking (C4)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, ClassVar

import numpy as np

from avialsync.core import analyzer_api as api
from avialsync.core import classical_csv_writer as csv_w
from avialsync.core import sidecar_names
from avialsync.core.calibration import CameraModel
from avialsync.core.rois import WellGridROI, combined_arena_mask
from avialsync.core.settings_schema import Setting
from avialsync.engine.pyav_reader import PyAVReader

from . import species_presets as presets
from .state_space import triangulate_multi_camera_tracks

OVERLAY_ID = "plugin.particle_tracker.detections"
TRACK_SCORER = "avialsync_particle_tracker"
_PRESETS = (
    "flies_walking",
    "flies_tethered_wba",
    "zebrafish_larval",
    "rodent_wireless",
    "rodent_tethered_ephys",
)
_PRESET_LABELS = (
    "Flies (walking / multi-well)",
    "Flies (tethered flight WBA)",
    "Zebrafish / fish (tail & 96-well)",
    "Rodent (wireless / open-field / maze)",
    "Rodent (tethered ephys / miniscope / opto)",
)
_POLARITIES = ("dark_on_light", "light_on_dark", "low_contrast_albino")
_POLARITY_LABELS = ("Dark on light", "Light on dark", "Low-contrast albino")
_FILTERS = ("kalman", "ca", "ctrv", "imm", "particle")
_FILTER_LABELS = (
    "Kalman CV + RTS smoother",
    "Kalman CA + RTS smoother",
    "CTRV unicycle EKF",
    "3-mode IMM (freeze / cruise / bout)",
    "Bayesian Particle Filter (SMC)",
)


def _resolve_setting(
    cfg_cls: Mapping[str, Any], run_cfg: Mapping[str, object], key: str, default: Any
) -> Any:
    ns_key = f"plugins/particle_tracker/{key}"
    if key in run_cfg:
        return run_cfg[key]
    return run_cfg[ns_key] if ns_key in run_cfg else cfg_cls.get(key, default)


def _frame_window(
    reader: PyAVReader, cam: api.CameraAnalyzerInput, ab: tuple[float, float] | None
) -> tuple[int, int]:
    total = reader.frame_count
    if ab is None or total == 0:
        return 0, total
    t0, t1 = float(cam.time_map.to_source(ab[0])), float(cam.time_map.to_source(ab[1]))
    lo, hi, ft = min(t0, t1), max(t0, t1), reader.frame_times
    start = max(0, int(np.searchsorted(ft, lo, side="left")))
    return start, min(total, max(start + 1, int(np.searchsorted(ft, hi, side="right"))))


def _wants_native_greyscale(reader: PyAVReader, polarity: str, headstage_leds: bool) -> bool:
    if headstage_leds:
        return False
    if polarity != "low_contrast_albino":
        return True
    fmt = getattr(reader.stream.codec_context, "format", None)
    comps = list(getattr(fmt, "components", []) or [])
    return max((int(getattr(c, "bits", 8)) for c in comps), default=8) > 8 or len(comps) <= 1


def _dispatch_preset(
    preset: str,
    times_s: np.ndarray,
    frames: list[np.ndarray],
    arena_m: np.ndarray | None,
    well_g: WellGridROI | None,
    cfg: Mapping[str, Any],
) -> presets.PresetOutput:
    pol = str(cfg["polarity"])
    if preset == "flies_walking":
        n_m = int(cfg["max_animals"])
        return presets.run_flies_walking(
            times_s, frames, arena_mask=arena_m, well_grid=well_g, polarity=pol, max_animals=n_m
        )
    if preset == "flies_tethered_wba":
        return presets.run_flies_tethered_wba(times_s, frames, polarity=pol)
    if preset == "zebrafish_larval":
        n_s = int(cfg["tail_segments"])
        return presets.run_zebrafish_larval(
            times_s, frames, arena_mask=arena_m, well_grid=well_g, polarity=pol, tail_segments=n_s
        )
    if preset == "rodent_tethered_ephys":
        wr, br, leds = (
            int(cfg["wire_radius_px"]),
            int(cfg["body_radius_px"]),
            bool(cfg["headstage_leds"]),
        )
        return presets.run_rodent_tethered_ephys(
            times_s,
            frames,
            arena_mask=arena_m,
            polarity=pol,
            wire_radius_px=wr,
            body_radius_px=br,
            headstage_leds=leds,
        )
    flt = str(cfg["filter_model"])
    return presets.run_rodent_wireless(
        times_s, frames, arena_mask=arena_m, polarity=pol, filter_model=flt
    )


def _target_path(output_dir: Path | None, media_path: Path, suffix: str) -> Path:
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir / f"{sidecar_names.flat_name(media_path)}{suffix}"
    return sidecar_names.beside(media_path, suffix)


def _pad_tracks_to_full_video(
    tracks: Mapping[str, np.ndarray], total_frames: int, indices: np.ndarray
) -> dict[str, np.ndarray]:
    padded: dict[str, np.ndarray] = {}
    for key, arr in tracks.items():
        full = np.full((total_frames, 3), np.nan, dtype=np.float64)
        full[indices] = arr
        padded[key] = full
    return padded


def _resolve_camera_model(
    cam: api.CameraAnalyzerInput, ctx: api.AnalyzerContext
) -> CameraModel | None:
    if cam.camera_model is not None or ctx.calibration is None:
        return cam.camera_model
    for cand in (cam.label, cam.camera_id, Path(cam.camera_id).stem, cam.media_path.stem):
        if (found := ctx.calibration.camera(cand)) is not None:
            return found
    return None


def _emit_triangulated_3d(
    ctx: api.AnalyzerContext,
    models: Mapping[str, CameraModel],
    m_times: Mapping[str, np.ndarray],
    f_idxs: Mapping[str, np.ndarray],
    prim_2d: Mapping[str, np.ndarray],
    preset: str,
) -> api.GeneratedTrackArtifact | None:
    usable = [cid for cid in prim_2d if cid in models]
    if len(usable) < 2 or len(m_times[usable[0]]) < 2:
        return None
    ref_id = usable[0]
    ref_t, ref_f, m_targets = m_times[ref_id], f_idxs[ref_id], prim_2d[ref_id].shape[1]
    aligned_2d: dict[str, np.ndarray] = {ref_id: prim_2d[ref_id]}
    for cid in usable[1:]:
        src_t, src_xy = m_times[cid], prim_2d[cid]
        if len(src_t) >= 2 and src_xy.shape[1] == m_targets:
            interp_xy = np.full((len(ref_t), m_targets, 2), np.nan, dtype=np.float64)
            for m in range(m_targets):
                fin = np.flatnonzero(np.all(np.isfinite(src_xy[:, m, :]), axis=1))
                if fin.size >= 2:
                    interp_xy[:, m, 0] = np.interp(ref_t, src_t[fin], src_xy[fin, m, 0])
                    interp_xy[:, m, 1] = np.interp(ref_t, src_t[fin], src_xy[fin, m, 1])
            aligned_2d[cid] = interp_xy
    if len(aligned_2d) < 2:
        return None
    xyz_all, err_px = triangulate_multi_camera_tracks(ref_t, models, aligned_2d)
    if xyz_all.shape[1] == 0 or not np.any(np.isfinite(xyz_all)):
        return None
    pts_3d = (
        {"centroid": xyz_all[:, 0, :]}
        if m_targets == 1
        else {f"ind{i + 1}_centroid": xyz_all[:, i, :] for i in range(m_targets)}
    )
    d3 = {
        ("reproj_error_px" if m_targets == 1 else f"ind{i + 1}_reproj_error_px"): err_px[:, i]
        for i in range(m_targets)
    }
    srcs = tuple(c.media_path for c in ctx.cameras)
    out_3d = _target_path(ctx.output_dir, ctx.cameras[0].media_path, "_avialtrack3d.csv")
    csv_w.write_tracked_3d_csv(
        out_3d,
        ref_f,
        ref_t,
        pts_3d,
        derived=d3,
        derived_units=dict.fromkeys(d3, "px"),
        sources=srcs,
    )
    return api.GeneratedTrackArtifact(out_3d, "pose3d", None, "pose3d", f"3D Classical ({preset})")


def _decode_camera_window(
    cam: api.CameraAnalyzerInput,
    ctx: api.AnalyzerContext,
    cfg: Mapping[str, Any],
    idx_n: tuple[int, int],
    progress: Callable[[int, str], None],
    is_cancelled: Callable[[], bool],
) -> tuple[int, np.ndarray, np.ndarray, list[np.ndarray]] | None:
    cam_idx, n_cams = idx_n
    with PyAVReader(cam.media_path) as reader:
        total_f = reader.frame_count
        start_i, stop_i = _frame_window(reader, cam, ctx.ab_range)
        grey = _wants_native_greyscale(reader, str(cfg["polarity"]), bool(cfg["headstage_leds"]))
        indices_l, src_times_l, frames = [], [], []
        span = max(1, stop_i - start_i)
        for f_idx, src_t, arr in reader.iter_frames(start_i, stop_i, native_greyscale=grey):
            if is_cancelled():
                return None
            indices_l.append(f_idx)
            src_times_l.append(src_t)
            frames.append(arr)
            if len(frames) % 20 == 0:
                pct = int((cam_idx + 0.6 * len(frames) / span) * 100 / max(1, n_cams))
                progress(min(95, pct), f"Decoding {cam.label} ({len(frames)}/{span} frames)")
    if not frames or is_cancelled():
        return None
    return total_f, np.asarray(indices_l, np.int64), np.asarray(src_times_l, np.float64), frames


def _write_camera_artifacts(
    cam: api.CameraAnalyzerInput,
    ctx: api.AnalyzerContext,
    preset: str,
    total_f: int,
    indices: np.ndarray,
    master_t: np.ndarray,
    out: presets.PresetOutput,
) -> list[api.GeneratedTrackArtifact]:
    padded = _pad_tracks_to_full_video(out.tracks, total_f, indices)
    p_path, srcs = (
        _target_path(ctx.output_dir, cam.media_path, "_avialtrack2d.csv"),
        (cam.media_path,),
    )
    csv_w.write_dlc_2d_csv(
        p_path,
        TRACK_SCORER,
        total_f,
        padded,
        individuals=out.individuals,
        bodyparts=out.bodyparts,
        sources=srcs,
    )
    arts = [
        api.GeneratedTrackArtifact(
            p_path, "pose2d", cam.camera_id, "overlay2d", f"{cam.label} ({preset})"
        )
    ]
    if out.derived:
        order = np.argsort(master_t, kind="mergesort")
        mt_s = master_t[order]
        dedup = np.ones(len(mt_s), dtype=bool)
        if len(mt_s) > 1:
            dedup[:-1] = np.diff(mt_s) > 0.0
        ts_p = _target_path(ctx.output_dir, cam.media_path, "_avialmetrics.csv")
        ch = {k: np.asarray(v, np.float64)[order][dedup] for k, v in out.derived.items()}
        csv_w.write_event_timeseries_csv(
            ts_p, mt_s[dedup], ch, units=out.units, triggers=out.triggers, sources=srcs
        )
        arts.append(
            api.GeneratedTrackArtifact(
                ts_p,
                "timeseries",
                cam.camera_id,
                "timeseries",
                f"{cam.label} kinematics",
                out.triggers,
            )
        )
    return arts


class ClassicalParticleTrackerPlugin(api.VideoAnalyzerPlugin):
    """Zero-AI classical thresholding, state-space, and de-cabled animal/particle tracker."""

    _configured: ClassVar[dict[str, Any]] = {}

    @classmethod
    def display_name(cls) -> str:
        return "Classical Particle & Arena Tracker"

    @classmethod
    def plugin_id(cls) -> str:
        return "particle_tracker"

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        grp = cls.display_name()
        return (
            Setting(
                "preset",
                "Species & arena preset",
                grp,
                "rodent_wireless",
                str,
                choices=_PRESETS,
                choice_labels=_PRESET_LABELS,
            ),
            Setting(
                "polarity",
                "Subject contrast polarity",
                grp,
                "dark_on_light",
                str,
                choices=_POLARITIES,
                choice_labels=_POLARITY_LABELS,
            ),
            Setting(
                "filter_model",
                "State-space motion model",
                grp,
                "kalman",
                str,
                choices=_FILTERS,
                choice_labels=_FILTER_LABELS,
            ),
            Setting("max_animals", "Maximum targets", grp, 1, int, minimum=1, maximum=96),
            Setting(
                "wire_radius_px", "Tether cable radius (px)", grp, 2, int, minimum=1, maximum=20
            ),
            Setting(
                "body_radius_px", "Body core radius (px)", grp, 14, int, minimum=4, maximum=120
            ),
            Setting("headstage_leds", "Track dual-LED headstage beacons", grp, False, bool),
            Setting(
                "tail_segments", "Midline / tail segments", grp, 10, int, minimum=7, maximum=15
            ),
            Setting("triangulate_3d", "Triangulate 3D across calibrated cameras", grp, True, bool),
        )

    @classmethod
    def configure(cls, values: dict[str, Any]) -> None:
        cls._configured = dict(values)

    @classmethod
    def overlay_layers(cls) -> tuple[api.OverlayLayerSpec, ...]:
        desc = "Classical zero-AI body ellipses, heading vectors, and skeletons."
        return (
            api.OverlayLayerSpec(
                OVERLAY_ID, "Particle tracker ellipses & headings", "Plugins", True, True, desc
            ),
        )

    def _effective_config(self, context: api.AnalyzerContext) -> dict[str, Any]:
        return {
            s.key: _resolve_setting(self._configured, context.settings, s.key, s.default)
            for s in self.settings()
        }

    def analyze(
        self,
        context: api.AnalyzerContext,
        progress: Callable[[int, str], None],
        is_cancelled: Callable[[], bool],
    ) -> api.AnalyzerResult:
        if not context.cameras:
            return api.AnalyzerResult(summary="No cameras supplied for particle tracking.")
        cfg = self._effective_config(context)
        preset, n_cams = str(cfg["preset"]), len(context.cameras)
        artifacts: list[api.GeneratedTrackArtifact] = []
        layer_overlays: dict[str, dict[int, api.PluginFrameOverlay]] = {}
        cam_models: dict[str, CameraModel] = {}
        cam_times, cam_indices, cam_primary = {}, {}, {}
        for idx, cam in enumerate(context.cameras):
            if is_cancelled():
                return api.AnalyzerResult(summary="Particle tracking cancelled.")
            progress(int(idx * 100 / n_cams), f"Tracking {cam.label} ({preset})")
            decoded = _decode_camera_window(
                cam, context, cfg, (idx, n_cams), progress, is_cancelled
            )
            if decoded is None:
                if is_cancelled():
                    return api.AnalyzerResult(summary="Particle tracking cancelled.")
                continue
            total_f, indices, src_times, frames = decoded
            master_t = np.asarray(cam.time_map.to_master_array(src_times), dtype=np.float64)
            arena_m = combined_arena_mask(cam.rois, frames[0].shape[:2]) if cam.rois else None
            well_g = next((r for r in cam.rois if isinstance(r, WellGridROI)), None)
            out = _dispatch_preset(preset, src_times, frames, arena_m, well_g, cfg)
            if is_cancelled():
                return api.AnalyzerResult(summary="Particle tracking cancelled.")
            artifacts.extend(
                _write_camera_artifacts(cam, context, preset, total_f, indices, master_t, out)
            )
            layer_overlays[cam.camera_id] = {int(indices[k]): ov for k, ov in out.overlays.items()}
            cam_times[cam.camera_id], cam_indices[cam.camera_id] = master_t, indices
            cam_primary[cam.camera_id] = out.primary_2d
            if (model := _resolve_camera_model(cam, context)) is not None:
                cam_models[cam.camera_id] = model
        if bool(cfg["triangulate_3d"]) and len(cam_models) >= 2 and not is_cancelled():
            if art_3d := _emit_triangulated_3d(
                context, cam_models, cam_times, cam_indices, cam_primary, preset
            ):
                artifacts.append(art_3d)
        progress(100, "Classical particle tracking complete.")
        ov_map = {OVERLAY_ID: layer_overlays} if layer_overlays else {}
        return api.AnalyzerResult(
            artifacts=tuple(artifacts),
            overlays=ov_map,
            summary=f"Tracked {len(layer_overlays)} camera(s) with preset {preset!r}.",
        )
