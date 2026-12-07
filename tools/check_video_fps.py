"""Inspect container frame timestamps and effective frame rate via ``VideoStandardLoader``."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from avialsync.loaders.video_standard import VideoStandardLoader

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VIDEO = REPOSITORY_ROOT / "tests" / "fixtures" / "videos" / "cfr_30fps_h264.mp4"


def main(argv: Sequence[str] | None = None) -> int:
    """Open a video file with ``VideoStandardLoader`` and summarize its frame deltas."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "video",
        nargs="?",
        type=Path,
        default=DEFAULT_VIDEO,
        help="Path to a video file (defaults to tests/fixtures/videos/cfr_30fps_h264.mp4).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    video_path: Path = args.video.resolve()
    video_loader = VideoStandardLoader()
    if video_loader.can_open(video_path) <= 0:
        print(f"Cannot open video at {video_path}.")
        return 1
    video_loader.open(video_path, {})
    video_times = video_loader.frame_times()
    if video_times is None or len(video_times) < 2:
        count = 0 if video_times is None else len(video_times)
        print(f"Video has {count} frame timestamp(s); declared FPS: {video_loader.fps():.2f}")
        return 0
    print(f"Video has {len(video_times)} frames.")
    print(f"First 5 video times: {video_times[:5]}")
    diffs = [
        float(video_times[i] - video_times[i - 1]) for i in range(1, min(100, len(video_times)))
    ]
    avg_diff = sum(diffs) / len(diffs)
    if avg_diff <= 0:
        print(f"Non-positive average frame delta: {avg_diff:.6f} s")
        return 1
    print(f"Average time diff: {avg_diff:.4f} s -> {1.0 / avg_diff:.2f} FPS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
