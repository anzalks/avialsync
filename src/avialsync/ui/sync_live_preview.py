"""Reversible live timeline preview for an unaccepted SyncWizard proposal.

Allows visually inspecting a proposed TimeMap on the live video panes and plot
traces (via 'Preview on timeline' or 'Check alignment') without recording an
AcceptSyncCommand or touching SyncProvenance, and guarantees restoration when
the preview is turned off, invalidated, cancelled, or just before acceptance
captures the true pre-preview baseline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from avialsync.core.timeline import PreparedExactMapping
from avialsync.ui.sync_acceptance import install_sync_mapping
from avialsync.ui.sync_lifecycle import as_window, source_mapping

if TYPE_CHECKING:
    from avialsync.ui.sync_wizard import SyncWizard


@dataclass(frozen=True)
class _SavedTargetMapping:
    """Exact pre-preview mapping snapshot for one target clock."""

    target_id: str
    offset: float
    drift_ms_per_hour: float
    exact_master: np.ndarray | None
    exact_source: np.ndarray | None
    exact_offset_anchor: float
    exact_drift_anchor: float
    had_recorded: bool
    recorded: tuple[float, float]


def is_preview_active(wizard: SyncWizard) -> bool:
    """Return whether *wizard* currently has a temporary TimeMap installed."""
    return wizard._live_preview_snapshot is not None


def apply_live_preview(wizard: SyncWizard) -> bool:
    """Temporarily place *wizard*'s current proposal on the live timeline."""
    proposal = wizard.proposal
    parent = as_window(wizard.parentWidget())
    if parent is None or proposal is None or not proposal.applicable:
        return False
    target_id = proposal.target_id
    raw_existing = wizard._live_preview_snapshot
    existing = raw_existing if isinstance(raw_existing, _SavedTargetMapping) else None
    if existing is not None and existing.target_id != target_id:
        restore_live_preview(wizard, sync_toggle=False)
        existing = None

    if existing is None:
        current = source_mapping(parent, target_id)
        if current is None:
            return False
        had_rec = target_id in parent._recorded_mappings
        rec = parent._recorded_mappings.get(target_id, (0.0, 0.0))
        existing = _SavedTargetMapping(
            target_id=target_id,
            offset=current.offset,
            drift_ms_per_hour=current.drift_ms_per_hour,
            exact_master=current._exact_master,
            exact_source=current._exact_source,
            exact_offset_anchor=current._exact_offset_anchor,
            exact_drift_anchor=current._exact_drift_anchor,
            had_recorded=had_rec,
            recorded=rec,
        )
        wizard._live_preview_snapshot = existing

    fit = proposal.fit
    prepared: PreparedExactMapping | None = getattr(fit, "prepared_mapping", None)
    exact_m = getattr(fit, "exact_master", None)
    exact_s = getattr(fit, "exact_source", None)
    if prepared is None and exact_m is not None and exact_s is not None:
        prepared = PreparedExactMapping.adopt(exact_m, exact_s)

    install_sync_mapping(
        parent,
        target_id,
        fit.offset,
        fit.drift_ms_per_hour,
        prepared=prepared,
        strict=False,
        anchor_offset=getattr(fit, "exact_offset_anchor", None),
        anchor_drift=getattr(fit, "exact_drift_anchor", None),
    )
    parent.player.seek(parent.clock.state.t, exact=True)
    _set_toggle_checked(wizard, True)
    return True


def restore_live_preview(wizard: SyncWizard, *, sync_toggle: bool = True) -> None:
    """Restore the target's pre-preview TimeMap without touching undo or provenance."""
    raw_snapshot = wizard._live_preview_snapshot
    snapshot = raw_snapshot if isinstance(raw_snapshot, _SavedTargetMapping) else None
    wizard._live_preview_snapshot = None
    if sync_toggle:
        _set_toggle_checked(wizard, False)
    if snapshot is None:
        return
    parent = as_window(wizard.parentWidget())
    if parent is None:
        return
    mapping = source_mapping(parent, snapshot.target_id)
    if mapping is not None and not (
        snapshot.exact_master is not None and snapshot.exact_source is not None
    ):
        # Clear any exact arrays installed by an exact preview before restoring affine values.
        mapping.set_mapping(snapshot.offset, snapshot.drift_ms_per_hour)
    prepared = (
        PreparedExactMapping.adopt(snapshot.exact_master, snapshot.exact_source)
        if snapshot.exact_master is not None and snapshot.exact_source is not None
        else None
    )
    install_sync_mapping(
        parent,
        snapshot.target_id,
        snapshot.offset,
        snapshot.drift_ms_per_hour,
        prepared=prepared,
        strict=False,
        anchor_offset=snapshot.exact_offset_anchor if prepared is not None else None,
        anchor_drift=snapshot.exact_drift_anchor if prepared is not None else None,
    )
    if snapshot.had_recorded:
        parent._recorded_mappings[snapshot.target_id] = snapshot.recorded
    else:
        parent._recorded_mappings.pop(snapshot.target_id, None)
    parent.player.seek(parent.clock.state.t, exact=True)


def _set_toggle_checked(wizard: SyncWizard, checked: bool) -> None:
    toggle = wizard._live_preview_toggle
    if toggle is not None:
        blocked = toggle.blockSignals(True)
        toggle.setChecked(checked)
        toggle.blockSignals(blocked)
