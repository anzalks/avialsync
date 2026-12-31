"""Validated fast PTS/keyframe index extraction from non-reordered MP4/MOV headers."""

from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Any

import av
import numpy as np

logger = logging.getLogger(__name__)

#: ISO BMFF container boxes whose children may hold sample-table atoms.
_CONTAINER_ATOMS = frozenset({b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts"})
#: Atoms that reorder presentation timestamps or fragment sample tables across chunks.
_REORDER_OR_FRAGMENT_ATOMS = frozenset({b"ctts", b"cslg", b"moof"})
#: File-size threshold above which avoiding a full-file USB/network demux pays off for H.264/HEVC.
DEFAULT_MP4_INDEX_MIN_BYTES = 32 * 1024 * 1024
_ALWAYS_FAST_CODECS = frozenset({"mpeg4", "mjpeg", "rawvideo"})


def mp4_has_reordering_atoms(path: Path) -> bool:
    """Return True if *path* lacks a clean ``moov`` or carries ``ctts``/``cslg``/``moof`` atoms."""
    try:
        file_size = path.stat().st_size
        if file_size < 16:
            return True
        found_moov = False
        with path.open("rb") as handle:
            stack: list[int] = [file_size]
            while stack:
                end = stack[-1]
                pos = handle.tell()
                if pos >= end:
                    stack.pop()
                    continue
                if end - pos < 8:
                    return True
                header = handle.read(8)
                if len(header) < 8:
                    return True
                size32, box_type = struct.unpack(">I4s", header)
                header_len = 8
                if size32 == 1:
                    ext = handle.read(8)
                    if len(ext) < 8:
                        return True
                    box_size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif size32 == 0:
                    box_size = end - pos
                else:
                    box_size = size32
                if box_size < header_len or pos + box_size > end:
                    return True
                if box_type in _REORDER_OR_FRAGMENT_ATOMS:
                    return True
                if box_type == b"moov":
                    found_moov = True
                if box_type in _CONTAINER_ATOMS:
                    stack.append(pos + box_size)
                else:
                    handle.seek(pos + box_size)
        return not found_moov
    except OSError:
        return True


def mp4_index_table(
    container: Any,
    stream: Any,
    path: Path,
    *,
    min_size_bytes: int = DEFAULT_MP4_INDEX_MIN_BYTES,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Return ``(pts_ticks, keyframe_indices)`` from an MP4/MOV header when provably exact."""
    fmt = (container.format.name or "").split(",")[0]
    if fmt != "mov" or not path.is_file():
        return None
    codec = stream.codec_context.name or ""
    try:
        if codec not in _ALWAYS_FAST_CODECS and path.stat().st_size < min_size_bytes:
            return None
    except OSError:
        return None
    if bool(stream.codec_context.has_b_frames) or mp4_has_reordering_atoms(path):
        return None
    declared = int(stream.frames or 0)
    if declared <= 0:
        return None
    try:
        entries = stream.index_entries
        if len(entries) != declared:
            return None
        ticks = np.fromiter((entry.timestamp for entry in entries), dtype=np.int64, count=declared)
        sizes = np.fromiter((entry.size for entry in entries), dtype=np.int64, count=declared)
        kf_mask = np.fromiter(
            (bool(entry.is_keyframe) for entry in entries), dtype=bool, count=declared
        )
    except (AttributeError, TypeError, ValueError):
        return None
    if (
        not len(ticks)
        or ticks[0] < 0
        or bool(np.any(sizes <= 0))
        or (len(ticks) > 1 and bool(np.any(np.diff(ticks) <= 0)))
    ):
        return None

    # Verify leading packets match header DTS/PTS/keyframe flags (catches edit-list shifts).
    checked = 0
    target_check = min(8, declared)
    try:
        for packet in container.demux(stream):
            if packet.pts is None:
                continue
            if (
                packet.pts != packet.dts
                or int(packet.pts) != int(ticks[checked])
                or bool(packet.is_keyframe) != bool(kf_mask[checked])
            ):
                return None
            checked += 1
            if checked >= target_check:
                break
    except (av.FFmpegError, OSError, ValueError):
        return None
    finally:
        try:
            container.seek(0)
        except (av.FFmpegError, OSError):
            logger.debug("Rewinding %s after MP4 header index check failed", path, exc_info=True)

    if checked < target_check:
        return None
    keyframes = np.flatnonzero(kf_mask).astype(np.int64)
    if not len(keyframes) or keyframes[0] != 0:
        keyframes = np.concatenate(([0], keyframes))
    return ticks, np.unique(keyframes)
