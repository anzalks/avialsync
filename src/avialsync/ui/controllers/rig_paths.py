"""Where a recording's pieces are: its cameras, its pose folder, the frame on screen.

Shared by the 3D-marker, calibration and wheel controllers,
which need the same four answers and must not each derive them their own way:
two opinions about "which frame is on screen" would key a marker and a wheel to
different frames for the same click (one authority names the frame).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from avialsync.core import calibration_ref


@dataclass(frozen=True)
class RigPathsContext:
    """Only the live facts needed to locate rig files and name a video frame."""

    video_paths: Callable[[], list[str]]
    pose_sources: Mapping[str, object]
    overlays: Mapping[str, Mapping[str, Mapping[str, Any]]]
    calibrated_videos: Callable[[], Collection[str]]
    frame_index: Callable[[int, float], int]


__all__ = ["camera_name", "open_videos", "pose3d_dir", "pose_2d_file", "frame_at"]


def camera_name(video: str) -> str:
    """The name marker files and a fitted calibration give a video's camera."""
    return Path(video).stem


def open_videos(context: RigPathsContext) -> list[str]:
    """Every video with a pane, in pane order."""
    return context.video_paths()


def _has_existing_prop_or_calib(folder: Path) -> bool:
    """Whether *folder* already holds a calibration or saved physical-prop sidecar."""
    if not folder.is_dir():
        return False
    return (folder / "calibration.toml").is_file() or any(folder.glob("*_prop.toml"))


def pose3d_dir(context: RigPathsContext) -> Path | None:
    """The recording's pose folder, shared by video-only and tracked imports."""
    videos = open_videos(context)
    video_root = _video_root(videos)
    if context.pose_sources:
        source = Path(next(iter(context.pose_sources)))
        owned = calibration_ref.pose3d_dir_for(source)
        if owned.name.lower() == calibration_ref.POSE_3D_DIR:
            return owned
        if video_root is None or source == video_root or video_root in source.parents:
            return (video_root or owned) / calibration_ref.POSE_3D_DIR
        return owned
    if video_root is None:
        return None
    shared_pose3d = video_root / calibration_ref.POSE_3D_DIR
    if len({Path(v).parent for v in videos}) > 1 and not _has_existing_prop_or_calib(shared_pose3d):
        for video in videos:
            candidate = Path(video).parent / calibration_ref.POSE_3D_DIR
            if _has_existing_prop_or_calib(candidate):
                return candidate
    return shared_pose3d


def _video_root(videos: list[str]) -> Path | None:
    """Nearest shared parent of the cameras, without inventing a filesystem root."""
    if not videos:
        return None
    first = Path(videos[0]).parent
    parents = [Path(video).parent for video in videos[1:]]
    for candidate in (first, *first.parents):
        if all(candidate == parent or candidate in parent.parents for parent in parents):
            return first if candidate == candidate.parent else candidate
    return first


def pose_2d_file(context: RigPathsContext, video: str) -> Path | None:
    """The 2D pose file drawn over *video* -- the ensemble when there are several."""
    entries = context.overlays.get(video, {})
    for source_id, entry in entries.items():
        if entry.get("is_ensemble"):
            return Path(source_id)
    return Path(next(iter(entries))) if entries else None


def frame_at(context: RigPathsContext, t_master: float) -> int | None:
    """The video frame on screen at *t_master*, named by the first calibrated pane."""
    videos = open_videos(context)
    calibrated = set(context.calibrated_videos())
    ordered = [v for v in videos if v in calibrated] or videos
    if not ordered:
        return None
    return context.frame_index(videos.index(ordered[0]), t_master)
