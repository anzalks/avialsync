"""Capture the first-session loading screenshots used in first-session.md.

Run with ``conda run -n avialsync python tools/generate_demo_screenshots.py``.
Builds short synthetic camera and sensor inputs in a temporary directory, so the
images are reproducible from a clean clone and never depend on private field data
(AGENTS.md rule 5).

**Do not set QT_QPA_PLATFORM=offscreen for this.** The offscreen plugin has no
native menu bar, so Qt draws one inside the window and every captured image
gains a File/View/Help strip that a real macOS user never sees. These run on a
real display.

The appearance is pinned to Dark below for the same reason the session is
checked in: an unpinned theme follows whichever preference the developer last
saved, so the same command produced light-mode images on one machine and
dark-mode on another, and the docs ended up with a mix.
"""

import argparse
import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication

from avialsync.engine.importer import ImportWorker
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.ui.main_window import MainWindow

sys.path.insert(0, str(Path(__file__).resolve().parent))
from screenshot_kit import (  # noqa: E402
    pin_appearance,
    pin_layout,
    settle,
    wait_until,
    write_synthetic_sync_fixture,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = REPOSITORY_ROOT / "docs" / "_static" / "screenshots"

WINDOW_SIZE = (1280, 860)


def generate_screenshots(out_dir: Path = DEFAULT_OUTPUT_DIR) -> None:
    """Write the first-session screenshots using synthetic inputs in a temporary directory."""
    with tempfile.TemporaryDirectory(prefix="avialsync-demo-screenshots-") as scratch:
        session = write_synthetic_sync_fixture(Path(scratch))
        _generate_screenshots(out_dir, session)


def _generate_screenshots(out_dir: Path, session: Path) -> None:
    inst = QApplication.instance()
    app = inst if isinstance(inst, QApplication) else QApplication(sys.argv)
    out_dir.mkdir(parents=True, exist_ok=True)
    pin_appearance(app)

    window = MainWindow()
    window.resize(*WINDOW_SIZE)
    window.show()
    settle(app)
    pin_layout(window)

    def save_shot(name: str) -> None:
        settle(app)
        window.transport.set_status("Ready")
        window.notifications.clear_all()
        settle(app)
        window.grab().save(str(out_dir / name))
        print(f"Saved {name}")

    # 1. Load Video
    video_path = session / "camera_1.mp4"
    video_loader = VideoStandardLoader()
    video_loader.open(video_path, {})
    window._on_video_opened(str(video_path), video_loader, str(video_path))
    wait_until(
        app,
        lambda: window.video_grid.panes[-1].surface._buffer is not None,
        "the first decoded video frame",
    )

    settle(app)
    save_shot("demo_step2_video_loaded.png")

    # 2. Load CSV synchronously
    csv_path = session / "signal_base.csv"
    worker = ImportWorker(csv_path, {}, CSVLoader)

    def on_finished(p, c, ch, b, i):
        window._on_import_finished(p, c, ch, b, i)

    worker.finished.connect(on_finished)
    worker.run()

    settle(app)
    save_shot("demo_step3_csv_loaded.png")

    # Close explicitly rather than letting the interpreter drop the window.
    window.close()
    settle(app)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Where to write the PNGs (default: docs/_static/screenshots).",
    )
    generate_screenshots(parser.parse_args().output_dir)


if __name__ == "__main__":
    main()
