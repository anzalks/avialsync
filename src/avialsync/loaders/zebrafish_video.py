"""HDF5-timed video loader for single and joined multi-trial zebrafish MP4 recordings.

Delegates multi-part segmented video manifests and exact hardware-timestamp
bindings to :class:`~avialsync.loaders.joined_parts.JoinedVideoSource` while
adding standalone single-MP4 HDF5 frame-timestamp discovery
(``<video_stem>.hdf5:/timestamps`` or
``<experiment>.hdf5:/repeat<RR>/raw_data/freely_swimming_full_movie_timestamps``).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from avialsync.core.errors import SourceOpenError
from avialsync.loaders.joined_parts import JoinedVideoSource, read_h5_timestamps
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.loaders.zebrafish_format import resolve_single_mp4_timestamps

#: Virtual child name under the first MP4 file for a joined multi-part stream.
ZEBRAFISH_JOINED_VIDEO = "zebrafish_joined_video"


class ZebrafishVideoSource(JoinedVideoSource):
    """Single or multi-trial joined zebrafish video timed by HDF5 frame timestamps."""

    _cache_tag_prefix = "zfvideo"
    _manifest_filename = "zebrafish_parts.segments.json"

    @classmethod
    def display_name(cls) -> str:
        return "Video"

    @classmethod
    def display_aliases(cls) -> list[str]:
        return ["Video (Joined Parts)"]

    @classmethod
    def can_open(cls, path: Path) -> float:
        """Claim virtual joined paths (1.0) and MP4s with zebrafish HDF5 frame timestamps (0.95)."""
        if path.name == ZEBRAFISH_JOINED_VIDEO and path.parent.is_file():
            return 1.0
        if path.is_file() and path.suffix.lower() == ".mp4":
            if resolve_single_mp4_timestamps(path) is not None:
                return 0.95
        return 0.0

    def open(self, path: Path, config: dict[str, Any]) -> None:
        self._parts_config = dict(config)
        parts_cfg = config.get("parts")
        if parts_cfg or path.name == ZEBRAFISH_JOINED_VIDEO:
            if not parts_cfg:
                raise SourceOpenError("Joined zebrafish video requires non-empty parts config.")
            super().open(path, dict(config))
            return

        self._parts = []
        self._joined = None
        VideoStandardLoader.open(self, path, dict(config))
        self._bind_single_hdf5_timestamps(path, config)

    def _bind_single_hdf5_timestamps(self, path: Path, config: dict[str, Any]) -> None:
        ts_h5_raw = config.get("timestamps_h5")
        ts_ds = str(config.get("timestamps_dataset") or "")
        if ts_h5_raw and ts_ds:
            ts_h5 = Path(str(ts_h5_raw))
        else:
            resolved = resolve_single_mp4_timestamps(path)
            if resolved is None:
                return
            ts_h5, ts_ds = resolved

        if self._frame_times is None or len(self._frame_times) < 2:
            return
        recorded = read_h5_timestamps(ts_h5, ts_ds)
        count = min(len(self._frame_times), len(recorded))
        if count < 2:
            return
        origin = float(config.get("epoch_origin", recorded[0]))
        master = recorded[:count] - origin
        source = np.asarray(self._frame_times[:count], dtype=np.float64)
        valid = (np.r_[True, np.diff(master) > 0.0]) & (np.r_[True, np.diff(source) > 0.0])
        master = np.ascontiguousarray(master[valid], dtype=np.float64)
        source = np.ascontiguousarray(source[valid], dtype=np.float64)
        if len(master) < 2:
            return
        self._exact_master = master
        self._exact_source = source
        self._timing_file = f"{ts_h5}#{ts_ds}"
        self._timing_summary_text = f"{ts_h5.name}:{ts_ds}"
        self._timing_start_epoch = origin

    def needs_conversion(self) -> bool:
        return bool(self._parts)

    def prepare_is_atomic(self) -> bool:
        return bool(self._parts)

    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        if not self._parts:
            return VideoStandardLoader.prepare(self, progress_cb)
        return super().prepare(progress_cb)

    def media_path(self) -> Path:
        if self._parts:
            return super().media_path()
        return VideoStandardLoader.media_path(self)
