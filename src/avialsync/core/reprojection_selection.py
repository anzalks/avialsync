"""Single headless authority for per-camera 3D-to-2D reprojection marker subsets.

Both live camera overlays (``tracking.reprojection`` and
``tracking.reprojection_skeleton``) and ``*_reprojected.csv`` exports read from
:class:`ReprojectionSelectionStore` so what is drawn on each camera view and
what is written to disk can never diverge.

Only cameras whose marker set has been restricted below the full available 3D
marker set are stored explicitly:

* A camera absent from ``overrides`` allows **every** 3D marker (the default,
  preserving newly added 3D markers automatically).
* A camera mapped to ``frozenset({"nose"})`` projects and exports **only**
  ``"nose"`` on that view.
* A camera mapped to ``frozenset()`` projects nothing on that view and is
  omitted from reprojected CSV export.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

__all__ = [
    "ReprojectionSelectionStore",
    "summarize_selected_markers",
]


class ReprojectionSelectionStore:
    """Per-camera filter of which 3D markers project onto each 2D camera view."""

    def __init__(self) -> None:
        self._overrides: dict[str, frozenset[str]] = {}
        self._observers: list[Callable[[], None]] = []

    def observe(self, callback: Callable[[], None]) -> None:
        """Register *callback* to run whenever selection state changes."""
        self._observers.append(callback)

    def _notify(self) -> None:
        for callback in list(self._observers):
            callback()

    def allows(self, video: str, marker: str) -> bool:
        """Return whether *marker* is enabled for 3D-to-2D reprojection on *video*."""
        allowed = self._overrides.get(video)
        return True if allowed is None else marker in allowed

    def selected_for(self, video: str, available: Sequence[str]) -> tuple[str, ...]:
        """Return the ordered subset of *available* markers enabled on *video*."""
        allowed = self._overrides.get(video)
        if allowed is None:
            return tuple(available)
        return tuple(marker for marker in available if marker in allowed)

    def has_override(self, video: str) -> bool:
        """Return whether *video* carries a restricted marker selection."""
        return video in self._overrides

    def has_any_override(self) -> bool:
        """Return whether any camera view carries a restricted marker selection."""
        return bool(self._overrides)

    @staticmethod
    def build_snapshot(
        selection_by_video: Mapping[str, Iterable[str]],
        all_markers: Sequence[str] = (),
    ) -> dict[str, tuple[str, ...]]:
        """Normalize per-video selections, dropping views where every marker is enabled."""
        full_set = frozenset(m for m in all_markers if m)
        snapshot: dict[str, tuple[str, ...]] = {}
        for video, chosen in sorted(selection_by_video.items()):
            if not video:
                continue
            unique = tuple(sorted({str(name) for name in chosen if str(name)}))
            if full_set and frozenset(unique) >= full_set:
                continue
            snapshot[str(video)] = unique
        return snapshot

    def snapshot(self) -> dict[str, tuple[str, ...]]:
        """Return a compact, immutable snapshot suitable for command-bus undo/redo."""
        return {video: tuple(sorted(names)) for video, names in sorted(self._overrides.items())}

    def apply_snapshot(self, snapshot: Mapping[str, Sequence[str]]) -> bool:
        """Adopt *snapshot* and notify observers when anything changed."""
        normalized = {
            str(video): frozenset(str(name) for name in names if str(name))
            for video, names in snapshot.items()
            if str(video)
        }
        if normalized == self._overrides:
            return False
        self._overrides = normalized
        self._notify()
        return True

    def clear(self) -> None:
        """Restore default all-markers behavior across every camera view."""
        if not self._overrides:
            return
        self._overrides.clear()
        self._notify()

    def forget_camera(self, video: str) -> None:
        """Drop any stored override for a camera removed from the session."""
        if video in self._overrides:
            del self._overrides[video]
            self._notify()

    def relink(self, relink_map: Mapping[str, str]) -> None:
        """Move stored camera keys onto relocated video paths."""
        if not relink_map or not self._overrides:
            return
        remapped = {relink_map.get(video, video): names for video, names in self._overrides.items()}
        if remapped != self._overrides:
            self._overrides = remapped
            self._notify()

    def to_dict(self) -> dict[str, list[str]]:
        """Serialize restricted per-camera marker subsets for ``SessionState``."""
        return {video: sorted(names) for video, names in sorted(self._overrides.items())}

    def load(self, payload: Mapping[str, Any] | None) -> None:
        """Restore per-camera marker subsets from a parsed session dictionary."""
        parsed: dict[str, frozenset[str]] = {}
        if isinstance(payload, Mapping):
            for video, raw_names in payload.items():
                if not video or not isinstance(raw_names, (list, tuple, set, frozenset)):
                    continue
                parsed[str(video)] = frozenset(str(n) for n in raw_names if str(n))
        if parsed != self._overrides:
            self._overrides = parsed
            self._notify()


def summarize_selected_markers(selected: Sequence[str], total: int) -> str | None:
    """Return a concise marker list when *selected* is a strict subset of *total*."""
    if total <= 0 or len(selected) >= total:
        return None
    if not selected:
        return "0 markers"
    preview = ", ".join(selected[:4])
    if len(selected) > 4:
        return f"{preview}, +{len(selected) - 4} more"
    return preview
