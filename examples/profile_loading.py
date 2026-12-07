"""Measure ``NeoLoader.open`` and ``VideoStandardLoader.open`` latency on fixtures or user paths."""

from __future__ import annotations

import argparse
import time
from collections.abc import Sequence
from pathlib import Path

from avialsync.loaders.neo_loader import NeoLoader
from avialsync.loaders.video_standard import VideoStandardLoader

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EPHYS_DIR = REPOSITORY_ROOT / "tests" / "fixtures" / "openephys_mock"
DEFAULT_VIDEO_PATH = REPOSITORY_ROOT / "tests" / "fixtures" / "videos" / "cfr_30fps_h264.mp4"


def main(argv: Sequence[str] | None = None) -> int:
    """Time opening an electrophysiology recording folder and a video recording."""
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

    ephys_dir: Path = args.ephys_dir.resolve()
    video_path: Path = args.video.resolve()

    loader = NeoLoader()
    try:
        t0 = time.perf_counter()
        loader.open(ephys_dir, {})
        t1 = time.perf_counter()
        print(f"NeoLoader.open took {t1 - t0:.2f} seconds")
    finally:
        loader.close()

    vloader = VideoStandardLoader()
    t0 = time.perf_counter()
    vloader.open(video_path, {})
    t1 = time.perf_counter()
    print(f"VideoStandardLoader.open took {t1 - t0:.2f} seconds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
