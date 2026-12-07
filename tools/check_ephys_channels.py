"""Inspect electrophysiology channels exposed by ``NeoLoader`` for a recording folder."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

from avialsync.loaders.neo_loader import NeoLoader

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EPHYS_DIR = REPOSITORY_ROOT / "tests" / "fixtures" / "openephys_mock"


def main(argv: Sequence[str] | None = None) -> int:
    """Open an electrophysiology folder with ``NeoLoader`` and print its channels."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "ephys_dir",
        nargs="?",
        type=Path,
        default=DEFAULT_EPHYS_DIR,
        help="Path to an electrophysiology recording folder (defaults to openephys_mock fixture).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO)

    ephys_dir: Path = args.ephys_dir.resolve()
    loader = NeoLoader()
    try:
        if loader.can_open(ephys_dir) <= 0:
            print(f"Cannot open ephys data at {ephys_dir}.")
            return 1
        loader.open(ephys_dir, {})
        channels = loader.channels()
        print(f"Loaded {len(channels)} channels.")
        for ch in channels:
            print(f"  - {ch.name} ({ch.rate_hz} Hz, {ch.unit}, {ch.dtype})")
        return 0
    finally:
        loader.close()


if __name__ == "__main__":
    raise SystemExit(main())
