"""UI-thread snapshots and ``File -> Export Changes...`` glue for mapped physical pose (D-266)."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from avialsync.core.arena_props import ArenaProp
from avialsync.core.channel_reader import MappedChannelReader
from avialsync.core.inspection import SourceInspection
from avialsync.core.pose import split_channel
from avialsync.core.prop_tracking_export import is_prop_tracking_3d_csv
from avialsync.core.sidecar_names import on_disk
from avialsync.core.timeline import TimeMap
from avialsync.engine.export_worker import ReaderReference
from avialsync.ui import roi_calibration_helpers
from avialsync.ui.controllers import corrections_controller, identity_controller, rig_paths
from avialsync.ui.export_dialog import PHYSICAL_MAPPED_POSE, ExportItem
from avialsync.ui.i18n import tr
from avialsync.ui.physical_pose_live import (
    PHYSICAL_POSE_DERIVED_PREFIX,
    cleanup_physical_pose_channels,
    physical_form_2d_overlays,
    physical_form_3d_wireframe,
    plot_physical_pose_channels,
    show_physical_form_live,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "PHYSICAL_POSE_DERIVED_PREFIX",
    "PhysicalPoseRuntimeState",
    "PhysicalPoseSelection",
    "apply_physical_pose_mapping_dict",
    "available_calibration_choices",
    "available_pose_sources",
    "build_physical_pose_job",
    "can_export_physical_pose",
    "can_map_physical_pose",
    "cleanup_physical_pose_channels",
    "open_physical_pose_dialog_modal",
    "physical_form_2d_overlays",
    "physical_form_3d_wireframe",
    "physical_pose_export_items",
    "physical_pose_job_for",
    "physical_pose_state",
    "physical_pose_target_path",
    "plot_physical_pose_channels",
    "restore_physical_pose_mappings",
    "serialize_physical_pose_mappings",
    "show_physical_form_live",
]


@dataclass
class PhysicalPoseSelection:
    """Per-source mapping choices configured in ``PhysicalPoseDialog``."""

    calib_key: tuple[str, str] | None = None
    selected_parts: tuple[str, ...] | None = None
    form_spec: Any = None
    include_speeds: bool = True
    include_form: bool = True
    include_zones: bool = True
    explicitly_configured: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize this selection to a JSON-safe ``SessionState`` mapping dict."""
        out: dict[str, Any] = {
            "include_speeds": bool(self.include_speeds),
            "include_form": bool(self.include_form),
            "include_zones": bool(self.include_zones),
            "explicitly_configured": bool(self.explicitly_configured),
        }
        if self.calib_key is not None:
            out["calib_key"] = [self.calib_key[0], self.calib_key[1]]
        if self.selected_parts is not None:
            out["selected_parts"] = list(self.selected_parts)
        if self.form_spec is not None:
            out["form_spec"] = {
                "spine_chain": list(self.form_spec.spine_chain),
                "head_pair": list(self.form_spec.head_pair) if self.form_spec.head_pair else None,
                "width_pair": (
                    list(self.form_spec.width_pair) if self.form_spec.width_pair else None
                ),
                "limb_pairs": [list(p) for p in self.form_spec.limb_pairs],
            }
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> PhysicalPoseSelection:
        """Reconstruct a :class:`PhysicalPoseSelection` from a persisted dict."""
        from avialsync.core.physical_animal_form import PhysicalBodyFormSpec

        ck_raw = raw.get("calib_key")
        calib_key = (
            (str(ck_raw[0]), str(ck_raw[1]))
            if isinstance(ck_raw, (list, tuple)) and len(ck_raw) == 2
            else None
        )
        sp_raw = raw.get("selected_parts")
        selected_parts = (
            tuple(str(p) for p in sp_raw) if isinstance(sp_raw, (list, tuple)) else None
        )
        spec: Any = None
        if isinstance(fs_raw := raw.get("form_spec"), Mapping):
            hp, wp = fs_raw.get("head_pair"), fs_raw.get("width_pair")
            lps = fs_raw.get("limb_pairs") or ()

            def _pair(v: Any) -> tuple[str, str] | None:
                if isinstance(v, (list, tuple)) and len(v) >= 2:
                    return (str(v[0]), str(v[1]))
                return None

            spec = PhysicalBodyFormSpec(
                spine_chain=tuple(str(s) for s in (fs_raw.get("spine_chain") or ())),
                head_pair=_pair(hp),
                width_pair=_pair(wp),
                limb_pairs=tuple(p for item in lps if (p := _pair(item)) is not None),
            )
        return cls(
            calib_key=calib_key,
            selected_parts=selected_parts,
            form_spec=spec,
            include_speeds=bool(raw.get("include_speeds", True)),
            include_form=bool(raw.get("include_form", True)),
            include_zones=bool(raw.get("include_zones", True)),
            explicitly_configured=bool(raw.get("explicitly_configured", True)),
        )


@dataclass
class PhysicalPoseRuntimeState:
    """Session-scoped configuration, live 2D/3D form result, and derived cache directories."""

    selections: dict[str, PhysicalPoseSelection] = field(default_factory=dict)
    active_source_id: str = ""
    live_result: Any = None
    live_calibration: Any = None
    live_arena: ArenaProp | None = None
    live_camera_id: str = ""
    derived_cache_dirs: dict[str, Path] = field(default_factory=dict)


def physical_pose_state(window: MainWindow) -> PhysicalPoseRuntimeState:
    """Return the session-scoped physical pose state attached to *window*."""
    state = window.__dict__.get("_physical_pose_state")
    if not isinstance(state, PhysicalPoseRuntimeState):
        state = PhysicalPoseRuntimeState()
        window.__dict__["_physical_pose_state"] = state
    return state


def _is_generated_3d_artifact(source_id: str) -> bool:
    from avialsync.core.physical_pose_export import is_physical_mapped_pose_csv

    disk, raw = on_disk(source_id), Path(source_id)
    return (
        is_prop_tracking_3d_csv(disk)
        or is_prop_tracking_3d_csv(raw)
        or is_physical_mapped_pose_csv(disk)
        or is_physical_mapped_pose_csv(raw)
    )


def available_pose_sources(window: MainWindow) -> list[tuple[str, str, str, tuple[str, ...]]]:
    """Return ``[(source_id, '2d'|'3d', camera_video, bodyparts), ...]``."""
    found: list[tuple[str, str, str, tuple[str, ...]]] = []
    seen: set[str] = set()
    for video, sources in sorted(window._overlay_sources.items()):
        for sid, entry in sorted(sources.items()):
            pts = entry.get("points") or {}
            if sid not in seen and pts:
                seen.add(sid)
                found.append((sid, "2d", video, tuple(pts.keys())))
    for sid in sorted(window._pose_3d_sources):
        if sid not in seen and not _is_generated_3d_artifact(sid):
            if triplets := _pose_3d_triplets(window, sid):
                seen.add(sid)
                found.append((sid, "3d", "", tuple(triplets.keys())))
    return found


def _pose_3d_triplets(
    window: MainWindow, source_id: str
) -> dict[str, tuple[MappedChannelReader, MappedChannelReader, MappedChannelReader]]:
    by_ch = {
        r.channel_id: r
        for r in window._pose_3d_sources.get(source_id, [])
        if isinstance(r, MappedChannelReader)
    }
    ins = window._inspections.get(source_id)
    pose = ins.pose if isinstance(ins, SourceInspection) else None
    if pose is not None:
        out = {
            pt.name: (by_ch[pt.channel("x")], by_ch[pt.channel("y")], by_ch[pt.channel("z")])
            for pt in pose.points_with("x", "y", "z")
            if {pt.channel("x"), pt.channel("y"), pt.channel("z")} <= set(by_ch)
        }
        if out:
            return out
    grouped: dict[str, dict[str, MappedChannelReader]] = {}
    for cid, reader in by_ch.items():
        if (sp := split_channel(cid)) is not None:
            grouped.setdefault(sp[0], {})[sp[1]] = reader
    return {
        k: (ax["x"], ax["y"], ax["z"]) for k, ax in grouped.items() if {"x", "y", "z"} <= set(ax)
    }


def available_calibration_choices(
    window: MainWindow, kind: str, camera_video: str
) -> list[tuple[tuple[str, str], str]]:
    """Return ``[((authority_kind, authority_id), label), ...]`` valid for a pose source."""
    choices: list[tuple[tuple[str, str], str]] = []
    all_calibs = window.roi_store.all_calibrations()
    if kind == "2d":
        if camera_video and (direct := window.roi_store.calibration_for(camera_video)) is not None:
            choices.append(
                (
                    ("roi", camera_video),
                    tr("ROI Physical Calibration — {cam} ({mode}, {units})").format(
                        cam=Path(camera_video).name, mode=direct.mode, units=direct.units
                    ),
                )
            )
        for cid, cal in all_calibs.items():
            if cid != camera_video and cal.mode != "arena_frame_3d":
                choices.append(
                    (
                        ("roi", cid),
                        tr("ROI Physical Calibration — {cam} ({mode}, {units})").format(
                            cam=Path(cid).name or cid, mode=cal.mode, units=cal.units
                        ),
                    )
                )
    else:
        for cid, cal in all_calibs.items():
            if cal.mode in ("arena_frame_3d", "box_3d_pnp"):
                choices.append(
                    (
                        ("roi", cid),
                        tr("ROI 3D Alignment — {cam} ({units})").format(
                            cam=Path(cid).name or cid, units=cal.units
                        ),
                    )
                )
    choices.extend(_arena_choices_for(window, kind, camera_video))
    return choices


def _arena_choices_for(
    window: MainWindow, kind: str, camera_video: str
) -> list[tuple[tuple[str, str], str]]:
    cam_name = rig_paths.camera_name(camera_video) if camera_video else ""
    out: list[tuple[tuple[str, str], str]] = []
    for prop in window.props_app.store:
        if not isinstance(prop, ArenaProp):
            continue
        lbl = tr("Arena Prop — {name} ({u})").format(name=prop.name, u=prop.units)
        if kind == "2d":
            pv_ok = len(prop._camera_clicks(cam_name)) >= 2 and (
                not prop.camera or not cam_name or prop.camera == cam_name
            )
            c3d_ok = (
                prop.has_3d()
                and roi_calibration_helpers.camera_model_for(window, camera_video) is not None
            )
            if pv_ok or c3d_ok:
                out.append((("arena", prop.name), lbl))
        elif prop.has_3d():
            out.append((("arena", prop.name), lbl))
    return out


def can_map_physical_pose(window: MainWindow) -> bool:
    """Return whether a 2D or 3D pose source and a physical calibration/Arena exist."""
    return any(
        bool(available_calibration_choices(window, kind, cam))
        for _sid, kind, cam, _parts in available_pose_sources(window)
    )


def can_export_physical_pose(window: MainWindow) -> bool:
    """Return whether at least one pose source can export ``*_physical_3d.csv``."""
    return can_map_physical_pose(window)


def physical_pose_target_path(source_id: str) -> Path:
    """Default ``<source_stem>_physical_3d.csv`` destination beside the pose file."""
    disk = on_disk(source_id)
    return disk.with_name(f"{disk.stem}_physical_3d.csv")


def physical_pose_export_items(window: MainWindow, *, has_manual_changes: bool) -> list[ExportItem]:
    """List ``*_physical_3d.csv`` items for pose sources with active physical calibration."""
    state = physical_pose_state(window)
    has_roi_calib = bool(window.roi_store.all_calibrations())
    items: list[ExportItem] = []
    for sid, kind, cam, parts in available_pose_sources(window):
        choices = available_calibration_choices(window, kind, cam)
        if not choices:
            continue
        sel = state.selections.get(sid, PhysicalPoseSelection())
        chosen_parts = sel.selected_parts if sel.selected_parts is not None else parts
        if not chosen_parts:
            continue
        auth = next((lbl for key, lbl in choices if key == sel.calib_key), choices[0][1])
        disk = on_disk(sid)
        items.append(
            ExportItem(
                kind=PHYSICAL_MAPPED_POSE,
                title=tr("Physical mapped tracking & body form — {source}").format(
                    source=disk.name
                ),
                detail=tr(
                    "Metric 3D coordinates ({n} bodypart(s)), perspective-corrected speed, "
                    "physical body-form morphometry, and zone occupancy via {auth}, with all "
                    "Fix Tracker and Fix Identities edits applied."
                ).format(n=len(chosen_parts), auth=auth),
                target=physical_pose_target_path(sid),
                source_id=sid,
                video=cam,
                selected=has_roi_calib or sel.explicitly_configured or not has_manual_changes,
            )
        )
    return items


def _unedited_ref(reader: MappedChannelReader, base_cache: Path | None) -> ReaderReference:
    from avialsync.core.cache_leases import pin_reader_directory

    ref = ReaderReference.from_reader(reader)
    if base_cache is not None and base_cache.is_dir() and ref.cache_dir != base_cache:
        return dataclasses.replace(ref, cache_dir=base_cache, _pin=pin_reader_directory(base_cache))
    return ref


def _resolve_authority(
    window: MainWindow, choices: list[tuple[tuple[str, str], str]], sel: PhysicalPoseSelection
) -> tuple[Any, ArenaProp | None]:
    calib_key = sel.calib_key if sel.calib_key in {k for k, _l in choices} else choices[0][0]
    calib = window.roi_store.calibration_for(calib_key[1]) if calib_key[0] == "roi" else None
    cand = window.props_app.store.get(calib_key[1]) if calib_key[0] == "arena" else None
    arena = cand if isinstance(cand, ArenaProp) else None
    if arena is None:
        arena = next((p for p in window.props_app.store if isinstance(p, ArenaProp)), None)
    return calib, arena


def build_physical_pose_job(
    window: MainWindow, source_id: str, *, target: Path | None = None
) -> Any:
    """Snapshot readers, ``EditProgram``, calibration, ROIs, and props on the UI thread."""
    from avialsync.core.physical_animal_form import infer_body_form_spec
    from avialsync.engine.physical_pose_job import PhysicalMappedPoseJob

    meta = next((row for row in available_pose_sources(window) if row[0] == source_id), None)
    if meta is None:
        return None
    _sid, kind, cam, all_parts = meta
    if not (choices := available_calibration_choices(window, kind, cam)):
        return None
    sel = physical_pose_state(window).selections.get(source_id, PhysicalPoseSelection())
    calib, arena = _resolve_authority(window, choices, sel)
    base_cache = identity_controller.cache_dir_for(window, source_id)
    axes, time_axis, tmap = _snapshot_pose_axes(window, source_id, kind, base_cache)
    if not axes:
        return None
    program = (
        None
        if window._show_original_tracker
        else identity_controller.program_for(window, source_id)
    )
    raw_ft = window._video_frame_times.get(cam) if cam else None
    frame_times = (
        np.asarray(raw_ft, dtype=np.float64).copy()
        if raw_ft is not None and len(raw_ft) > 0
        else None
    )
    chosen = sel.selected_parts if sel.selected_parts is not None else all_parts
    form_spec = sel.form_spec if sel.form_spec is not None else infer_body_form_spec(all_parts)
    return PhysicalMappedPoseJob(
        target=target or physical_pose_target_path(source_id),
        source=on_disk(source_id),
        axes=axes,
        time_axis=time_axis,
        edit_program=program,
        frame_times=frame_times,
        time_map=tmap,
        calibration=calib,
        arena=arena,
        rois=window.roi_store.for_camera(cam) if cam else (),
        props=tuple(window.props_app.store),
        form_spec=form_spec,
        camera_model=roi_calibration_helpers.camera_model_for(window, cam),
        selected_parts=tuple(chosen),
        include_speeds=sel.include_speeds,
        include_form=sel.include_form,
        include_zones=sel.include_zones,
    )


def _snapshot_pose_axes(
    window: MainWindow, source_id: str, kind: str, base_cache: Path | None
) -> tuple[dict[str, tuple[ReaderReference, ...]], ReaderReference | None, TimeMap]:
    axes: dict[str, tuple[ReaderReference, ...]] = {}
    first_reader: MappedChannelReader | None = None
    if kind == "2d":
        for name, pair in corrections_controller.points_for(window, source_id).items():
            first_reader = first_reader or pair[0]
            axes[name] = (_unedited_ref(pair[0], base_cache), _unedited_ref(pair[1], base_cache))
    else:
        for name, trip in _pose_3d_triplets(window, source_id).items():
            first_reader = first_reader or trip[0]
            axes[name] = tuple(_unedited_ref(r, base_cache) for r in trip)
    if first_reader is None:
        return {}, None, TimeMap()
    return axes, _unedited_ref(first_reader, base_cache), first_reader.time_map.copy()


def physical_pose_job_for(window: MainWindow, item: ExportItem) -> object | None:
    """Build ``PhysicalMappedPoseJob`` for ``ChangesExportWorker``."""
    job: object | None = build_physical_pose_job(window, item.source_id, target=item.target)
    return job


def open_physical_pose_dialog_modal(window: MainWindow, parent: Any = None) -> bool:
    """Open ``PhysicalPoseDialog`` modally when launched from ``ExportChangesDialog``."""
    from PySide6.QtWidgets import QDialog

    from avialsync.ui.physical_pose_dialog import PhysicalPoseDialog

    return (
        PhysicalPoseDialog(window, parent=parent, modal=True).exec() == QDialog.DialogCode.Accepted
    )


def apply_physical_pose_mapping_dict(
    window: MainWindow, source_id: str, mapping: Mapping[str, Any] | None
) -> None:
    """Apply or clear one pose source's physical mapping dict and refresh UI."""
    from avialsync.ui.physical_pose_live import schedule_physical_pose_refresh

    st = physical_pose_state(window)
    if mapping is None:
        st.selections.pop(source_id, None)
    else:
        st.selections[source_id] = PhysicalPoseSelection.from_dict(mapping)
    dlg = getattr(window.roi_tool, "physical_pose_dialog", None)
    if dlg is not None:
        dlg.refresh()
    window._refresh_action_availability()
    schedule_physical_pose_refresh(window, source_id)


def serialize_physical_pose_mappings(window: MainWindow) -> dict[str, dict[str, Any]]:
    """Serialize all configured physical pose mappings for ``SessionState``."""
    return {
        sid: sel.to_dict() for sid, sel in physical_pose_state(window).selections.items() if sid
    }


def restore_physical_pose_mappings(
    window: MainWindow,
    raw: Mapping[str, Any] | None,
    relink_map: Mapping[str, str] | None = None,
) -> None:
    """Restore ``SessionState.physical_pose_mappings`` with optional source relinking."""
    st = physical_pose_state(window)
    st.selections.clear()
    if not isinstance(raw, Mapping):
        return
    relink = relink_map or {}
    for sid, entry in raw.items():
        if not isinstance(entry, Mapping):
            continue
        mapped_sid = str(relink.get(str(sid), str(sid)))
        sel = PhysicalPoseSelection.from_dict(entry)
        if sel.calib_key is not None and sel.calib_key[0] == "roi":
            sel.calib_key = ("roi", str(relink.get(sel.calib_key[1], sel.calib_key[1])))
        st.selections[mapped_sid] = sel
    dlg = getattr(window.roi_tool, "physical_pose_dialog", None)
    if dlg is not None:
        dlg.refresh()
