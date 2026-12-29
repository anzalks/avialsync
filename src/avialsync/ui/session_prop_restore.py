"""Session persistence and restoration for physical props, derived traces, and live body form."""

from __future__ import annotations

import dataclasses
import logging
import os
import tempfile
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer

from avialsync.core import prop_file
from avialsync.core.channel_reader import ChannelKey
from avialsync.core.physical_props import BallProp, BeltProp, PhysicalProp
from avialsync.core.session import SessionState, TriggerEntry
from avialsync.core.toml_format import toml_value
from avialsync.core.wheel import Wheel
from avialsync.ui.controllers import rig_paths
from avialsync.ui.physical_pose_export_ui import (
    PHYSICAL_POSE_DERIVED_PREFIX,
    available_pose_sources,
    physical_pose_state,
    plot_physical_pose_channels,
    show_physical_form_live,
)
from avialsync.ui.prop_tracking_channels import (
    DERIVED_SOURCE_PREFIX,
    plot_derived_prop_channels,
)

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)

__all__ = [
    "collect_session_prop_state",
    "reset_session_prop_state",
    "restore_session_prop_state",
    "serialize_props_snapshot",
]


def _pin_toml_sources(raw_text: str, folder: Path) -> str:
    """Convert tmp-relative source paths in a snapshot TOML into exact logical source paths."""
    lines = raw_text.splitlines()
    out: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if (
            idx + 1 < len(lines)
            and " = " in line
            and lines[idx + 1].strip() == f"{line.split(' = ', 1)[0].strip()}_relative = true"
        ):
            key, rhs = line.split(" = ", 1)
            parsed_val = tomllib.loads(f"v = {rhs}")["v"]
            if isinstance(parsed_val, str):
                abs_src = os.path.abspath(folder / parsed_val)
                out.append(f"{key} = {toml_value(abs_src)}")
                out.append(f"{key.strip()}_relative = false")
                idx += 2
                continue
        out.append(line)
        idx += 1
    return "\n".join(out) + ("\n" if raw_text.endswith("\n") else "")


def serialize_props_snapshot(window: MainWindow) -> dict[str, str]:
    """Render every live physical prop in ``props_app.store`` to a v3 TOML string."""
    props = list(window.props_app.store)
    if not props:
        return {}
    snapshot: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="avialsync-props-") as tmp:
        tmp_dir = Path(os.path.realpath(tmp))
        for prop in props:
            try:
                written = prop_file.write_prop(tmp_dir, prop, overwrite_existing=True)
                raw_toml = written.read_text(encoding="utf-8")
                snapshot[prop.name] = _pin_toml_sources(raw_toml, tmp_dir)
            except Exception:  # noqa: BLE001
                logger.warning("Could not snapshot prop %r into session state", prop.name)
    return snapshot


def _collect_plotted_derived_sources(window: MainWindow) -> list[dict[str, Any]]:
    by_sid: dict[str, dict[str, Any]] = {}
    for row in window.plot_pane.channels:
        sid = row.reader.source_id
        if sid.startswith(DERIVED_SOURCE_PREFIX):
            kind, key = "prop_derived", sid.removeprefix(DERIVED_SOURCE_PREFIX)
        elif sid.startswith(PHYSICAL_POSE_DERIVED_PREFIX):
            kind, key = "physical_pose", sid.removeprefix(PHYSICAL_POSE_DERIVED_PREFIX)
        else:
            continue
        if not key:
            continue
        entry = by_sid.setdefault(sid, {"kind": kind, "key": key, "visibility": {}, "pinned": []})
        entry["visibility"][row.name] = bool(row.visible)
        if row.pinned and row.name not in entry["pinned"]:
            entry["pinned"].append(row.name)
    for _cache_src, pending_name, _tm, sid, vis in getattr(window.plot_pane, "_pending_rows", ()):
        if sid.startswith(DERIVED_SOURCE_PREFIX):
            kind, key = "prop_derived", sid.removeprefix(DERIVED_SOURCE_PREFIX)
        elif sid.startswith(PHYSICAL_POSE_DERIVED_PREFIX):
            kind, key = "physical_pose", sid.removeprefix(PHYSICAL_POSE_DERIVED_PREFIX)
        else:
            continue
        if key:
            entry = by_sid.setdefault(
                sid, {"kind": kind, "key": key, "visibility": {}, "pinned": []}
            )
            entry["visibility"].setdefault(pending_name, bool(vis))
    return list(by_sid.values())


def collect_session_prop_state(window: MainWindow) -> dict[str, Any]:
    """Collect ``SessionState`` fields for physical props, derived plots, and live form."""
    st = physical_pose_state(window)
    live_src = st.active_source_id if st.live_result is not None and st.active_source_id else ""
    return {
        "plotted_derived_sources": _collect_plotted_derived_sources(window),
        "live_physical_form_source": live_src,
        "props_snapshot": serialize_props_snapshot(window),
    }


def _relink_prop(prop: PhysicalProp, relink_map: Mapping[str, str]) -> PhysicalProp:
    relinked: PhysicalProp = prop
    if isinstance(relinked, Wheel) and relinked.binding is not None:
        sid = str(relink_map.get(relinked.binding.source_id, relinked.binding.source_id))
        if sid != relinked.binding.source_id:
            relinked = dataclasses.replace(
                relinked, binding=dataclasses.replace(relinked.binding, source_id=sid)
            )
    elif isinstance(relinked, BeltProp) and relinked.binding is not None:
        sid = str(relink_map.get(relinked.binding.source_id, relinked.binding.source_id))
        if sid != relinked.binding.source_id:
            relinked = dataclasses.replace(
                relinked, binding=dataclasses.replace(relinked.binding, source_id=sid)
            )
    elif isinstance(relinked, BallProp) and relinked.binding is not None:
        sid = str(relink_map.get(relinked.binding.source_id, relinked.binding.source_id))
        if sid != relinked.binding.source_id:
            relinked = dataclasses.replace(
                relinked, binding=dataclasses.replace(relinked.binding, source_id=sid)
            )
    ctx = relinked.context
    if ctx.cameras:
        cams = tuple(
            dataclasses.replace(c, source=str(relink_map.get(c.source, c.source)))
            for c in ctx.cameras
        )
        if cams != ctx.cameras:
            relinked = dataclasses.replace(relinked, context=dataclasses.replace(ctx, cameras=cams))
    return relinked


def _restore_props_from_snapshot(
    window: MainWindow, snapshot: Mapping[str, str], relink_map: Mapping[str, str]
) -> None:
    if not snapshot:
        return
    base = (
        rig_paths.pose3d_dir(window.rig_paths)
        or (window.session_runtime.path.parent if window.session_runtime.path else None)
        or Path.cwd()
    )
    restored: list[PhysicalProp] = []
    for name, toml_text in snapshot.items():
        try:
            doc = tomllib.loads(toml_text)
            virtual_path = prop_file.prop_path(base, name)
            parsed, issue = prop_file._parse(doc, virtual_path)
            if issue is None and parsed is not None:
                restored.append(_relink_prop(parsed, relink_map))
        except Exception:  # noqa: BLE001
            logger.warning("Could not restore prop %r from session snapshot", name)
    if restored:
        window.props_app._edited.update(p.name for p in restored)
        window.props_app.store.load(restored)
        window.props_app.refresh()


def _seed_operant_triggers(
    window: MainWindow, triggers: list[TriggerEntry], relink_map: Mapping[str, str]
) -> None:
    for entry in triggers:
        mapped = str(relink_map.get(entry.path, entry.path))
        csv_path = Path(mapped)
        raw_trains = entry.config.get("trains") if isinstance(entry.config, dict) else None
        if not csv_path.is_file() or not isinstance(raw_trains, list):
            continue
        channels = {
            str(t["column"]): str(t.get("kind", "sparse_events"))
            for t in raw_trains
            if isinstance(t, dict) and t.get("column") and t.get("mode", "level") == "level"
        }
        if channels:
            window.analyzer_host.register_csv_triggers(csv_path, channels)


def _sources_still_loading(window: MainWindow) -> bool:
    return bool(
        window.import_state.active_thread is not None
        or window.import_state.pending
        or window.video_load_state.active_probes
        or window.video_load_state.pending
    )


def _apply_saved_row_prefs(
    window: MainWindow, sid: str, vis: Mapping[str, bool], pins: list[str], tries: int = 40
) -> None:
    rows = [r for r in window.plot_pane.channels if r.reader.source_id == sid]
    if not rows:
        if tries > 0 and not getattr(window.plot_pane, "_closed", False):
            QTimer.singleShot(
                35, window, lambda: _apply_saved_row_prefs(window, sid, vis, pins, tries - 1)
            )
        return
    updates = {ChannelKey(sid, ch): bool(want) for ch, want in vis.items()}
    if updates:
        window.plot_pane.set_channels_visible(updates)
    for ch in pins:
        window.plot_pane.set_channel_pinned(ChannelKey(sid, ch), True)


def _restore_derived_and_live_form(
    window: MainWindow,
    derived_specs: list[dict[str, Any]],
    live_form_src: str,
    relink_map: Mapping[str, str],
    generation: int,
    attempts_left: int = 80,
) -> None:
    if generation != window.session_runtime.generation:
        return
    if _sources_still_loading(window) and attempts_left > 0:
        QTimer.singleShot(
            50,
            window,
            lambda: _restore_derived_and_live_form(
                window, derived_specs, live_form_src, relink_map, generation, attempts_left - 1
            ),
        )
        return
    for spec in derived_specs:
        kind = str(spec.get("kind", ""))
        raw_key = str(spec.get("key", ""))
        raw_vis = spec.get("visibility")
        vis: dict[str, bool] = (
            {str(k): bool(v) for k, v in raw_vis.items()} if isinstance(raw_vis, Mapping) else {}
        )
        pins = list(spec.get("pinned") or [])
        if kind == "prop_derived" and raw_key:
            if plot_derived_prop_channels(window, raw_key, quiet=True) and (vis or pins):
                _apply_saved_row_prefs(window, f"{DERIVED_SOURCE_PREFIX}{raw_key}", vis, pins)
        elif kind == "physical_pose" and raw_key:
            mapped_src = str(relink_map.get(raw_key, raw_key))
            if plot_physical_pose_channels(window, mapped_src, quiet=True) and (vis or pins):
                _apply_saved_row_prefs(
                    window, f"{PHYSICAL_POSE_DERIVED_PREFIX}{mapped_src}", vis, pins
                )

    target_live = str(relink_map.get(live_form_src, live_form_src)) if live_form_src else ""
    if not target_live and window.overlay_state.is_visible("tracking.physical_form"):
        st = physical_pose_state(window)
        pose_sids = [row[0] for row in available_pose_sources(window)]
        target_live = next((s for s in pose_sids if s in st.selections), "")
    if target_live:
        show_physical_form_live(window, target_live)


def restore_session_prop_state(
    window: MainWindow, state: SessionState, relink_map: Mapping[str, str]
) -> None:
    """Restore session props snapshot, operant triggers, derived plots, and live body form."""
    _restore_props_from_snapshot(window, getattr(state, "props_snapshot", {}) or {}, relink_map)
    _seed_operant_triggers(window, list(getattr(state, "triggers", ()) or ()), relink_map)
    derived_specs = list(getattr(state, "plotted_derived_sources", ()) or ())
    live_src = str(getattr(state, "live_physical_form_source", "") or "")
    if derived_specs or live_src or window.overlay_state.is_visible("tracking.physical_form"):
        gen = window.session_runtime.generation
        QTimer.singleShot(
            25,
            window,
            lambda: _restore_derived_and_live_form(
                window, derived_specs, live_src, dict(relink_map), gen
            ),
        )


def reset_session_prop_state(window: MainWindow) -> None:
    """Clear live physical-form state and derived caches when resetting the session."""
    st = physical_pose_state(window)
    st.live_result = st.live_calibration = st.live_arena = None
    st.live_camera_id = ""
    st.active_source_id = ""
