"""Inverse-operation commands for physical pose mapping, plot layout, ethogram, and batches."""

from __future__ import annotations

import dataclasses
from typing import Any

from avialsync.core.document import MutationTarget, released

__all__ = [
    "BatchCommand",
    "SetEthogramSlotsCommand",
    "SetPhysicalPoseMappingCommand",
    "SetPlotViewStateCommand",
]


@dataclasses.dataclass
class BatchCommand:
    """Execute and revert several commands atomically as one undo step."""

    commands: tuple[Any, ...]
    label: str
    command_id: str = "batch"

    def apply(self, target: MutationTarget) -> None:
        """Apply child commands in forward order."""
        for command in self.commands:
            command.apply(target)

    def revert(self, target: MutationTarget) -> None:
        """Revert child commands in reverse order."""
        for command in reversed(self.commands):
            command.revert(target)

    def merge(self, other: object) -> bool:
        """Batched operations never coalesce with subsequent edits."""
        del other
        return False

    def merge_with(self, other: object) -> None:
        """Return ``None`` so :class:`~avialsync.core.document.Document` does not coalesce."""
        del other
        return None

    def release(self) -> None:
        """Release any bulk resources retained by child commands on eviction."""
        released(self.commands)


@dataclasses.dataclass
class SetPhysicalPoseMappingCommand:
    """Configure or clear physical-space pose mapping for one pose source."""

    source_id: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    label: str = "Configure physical space mapping"
    command_id: str = "tracking.physical_pose"

    def apply(self, target: MutationTarget) -> None:
        """Apply the updated physical pose mapping configuration."""
        target.set_physical_pose_mapping(self.source_id, self.after)

    def revert(self, target: MutationTarget) -> None:
        """Restore the previous physical pose mapping configuration."""
        target.set_physical_pose_mapping(self.source_id, self.before)


@dataclasses.dataclass
class SetPlotViewStateCommand:
    """Change the plot presentation mode and pinned channel ordering."""

    before_mode: str
    after_mode: str
    before_pins: tuple[tuple[str, str], ...]
    after_pins: tuple[tuple[str, str], ...]
    label: str = "Change plot view"
    command_id: str = "plot.view_state"

    def apply(self, target: MutationTarget) -> None:
        """Apply the new plot layout mode and pinned channels."""
        target.set_plot_view_state(self.after_mode, self.after_pins)

    def revert(self, target: MutationTarget) -> None:
        """Restore the previous plot layout mode and pinned channels."""
        target.set_plot_view_state(self.before_mode, self.before_pins)


@dataclasses.dataclass
class SetEthogramSlotsCommand:
    """Replace the session's configured ethogram hotkey definitions."""

    before: tuple[dict[str, Any], ...]
    after: tuple[dict[str, Any], ...]
    label: str = "Edit ethogram keys"
    command_id: str = "annotations.ethogram"

    def apply(self, target: MutationTarget) -> None:
        """Apply the updated ethogram slot definitions."""
        target.set_ethogram_slots(self.after)

    def revert(self, target: MutationTarget) -> None:
        """Restore the previous ethogram slot definitions."""
        target.set_ethogram_slots(self.before)
