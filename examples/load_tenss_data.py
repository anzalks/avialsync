"""Example script inspecting an electrophysiology folder and video file via built-in loaders."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

from avialsync.loaders.neo_loader import NeoLoader
from avialsync.loaders.video_standard import VideoStandardLoader

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EPHYS_DIR = REPOSITORY_ROOT / "tests" / "fixtures" / "openephys_mock"
DEFAULT_VIDEO_PATH = REPOSITORY_ROOT / "tests" / "fixtures" / "videos" / "cfr_30fps_h264.mp4"


def main(argv: Sequence[str] | None = None) -> int:
    """Open an electrophysiology folder and a video recording and summarize both."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ephys-dir",
        type=Path,
        default=DEFAULT_EPHYS_DIR,
        help="Path to an electrophysiology recording folder (defaults to openephys_mock fixture).",
    )
    parser.add_argument(
        "--video",
        type=Path,
        default=DEFAULT_VIDEO_PATH,
        help="Path to a video recording (defaults to cfr_30fps_h264.mp4 fixture).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO)

    ephys_dir: Path = args.ephys_dir.resolve()
    video_path: Path = args.video.resolve()

    print(f"Checking Ephys Data at {ephys_dir}...")
    loader = NeoLoader()
    try:
        can_open_score = loader.can_open(ephys_dir)
        print(f"can_open() score for ephys dir: {can_open_score}")

        if can_open_score > 0:
            loader.open(ephys_dir, {})
            channels = loader.channels()
            print(f"Loaded {len(channels)} channels.")
            if channels:
                print("First 3 channels:")
                for ch in channels[:3]:
                    print(f"  - {ch.name} ({ch.rate_hz} Hz, {ch.unit}, {ch.dtype})")

                ch_name = channels[0].name
                print(f"Reading first chunk of {ch_name}...")
                chunk_iter = loader.read_chunks(ch_name)
                try:
                    t, data = next(chunk_iter)
                    print(f"  -> Read {len(t)} samples. t[0]={t[0]:.4f}, data[0]={data[0]:.4f}")
                except StopIteration:
                    print("  -> No data found.")
        else:
            print("Cannot open ephys data.")
    finally:
        loader.close()

    print("\n-------------------------------\n")
    print(f"Checking Video Data at {video_path}...")
    video_loader = VideoStandardLoader()
    video_score = video_loader.can_open(video_path)
    print(f"can_open() score for video: {video_score}")

    if video_score > 0:
        video_loader.open(video_path, {})
        meta = video_loader.video_metadata()
        print(f"Video format: {meta.width}x{meta.height}, {video_loader.fps()} FPS")
        print(f"Codec: {meta.codec}, Duration: {meta.duration:.2f}s")
    else:
        print("Cannot open video data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
