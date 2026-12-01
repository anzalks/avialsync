"""CLI entry point."""

import argparse
import locale
import os
import sys
import time
from importlib.resources import files
from pathlib import Path

from avialsync import __version__


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the supported AvialSync command-line arguments."""
    parser = argparse.ArgumentParser(prog="avialsync")
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("demo", "open", "plugin-check"),
        help=(
            "demo: generate and load the inspection demo. open: load PATH. "
            "plugin-check: list plugins, and check how they lay out PATH if given."
        ),
    )
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="Session file (.avv) or a folder of recordings, for 'open'.",
    )
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--output",
        type=Path,
        help="plugin-check: also write the report here (an installed app has no terminal).",
    )
    args = parser.parse_args(argv)
    if args.command == "open":
        if args.path is None:
            parser.error("open needs a path: avialsync open <session.avv|folder>")
        if not args.path.exists():
            # Refuse before Qt starts: a missing path is a typo, and reporting
            # it in a dialog behind a window that has already opened is worse
            # than reporting it on the terminal that issued the command.
            parser.error(f"no such file or folder: {args.path}")
    elif args.command == "plugin-check":
        if args.path is not None and not args.path.exists():
            parser.error(f"no such file or folder: {args.path}")
    elif args.path is not None:
        parser.error(f"'{args.command}' takes no path argument")
    return args


def _plugin_check(path: Path | None, output: Path | None) -> int:
    """Run the headless plugin check; 0 when nothing is wrong."""
    from avialsync.core.plugin_check import check_path, list_plugins
    from avialsync.core.registry import LoaderRegistry

    registry = LoaderRegistry()
    report = list_plugins(registry)
    if path is not None:
        checked = check_path(registry, path)
        report.lines += ["", *checked.lines]
        report.problems += checked.problems
    text = report.text()
    if output is not None:
        output.write_text(text + "\n", encoding="utf-8")
    if sys.stdout is not None:
        print(text)
    return 0 if report.ok else 1


def main() -> None:
    args = _parse_args(sys.argv[1:])
    if args.command == "plugin-check":
        sys.exit(_plugin_check(args.path, args.output))

    # Before anything can log. Without this the stdlib's last-resort handler
    # prints bare messages, so AvialSync's own reports and a dependency's are
    # indistinguishable on the terminal.
    from avialsync.logging_setup import configure_logging

    configure_logging()

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from avialsync.demo import DEMO_CHANNEL_COUNT, DEMO_VIDEO_COUNT, DemoLaunch
    from avialsync.ui.i18n import install_translator
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.theme import load_saved_font_size, load_saved_theme
    from avialsync.ui.time_format import apply_number_locale

    app = QApplication(sys.argv)
    app_icon = QIcon(str(files("avialsync.resources").joinpath("avialsync.png")))
    app.setWindowIcon(app_icon)

    # Before any widget is built: a translator installed afterwards does not
    # retranslate text already set. Silent when no catalogue matches the
    # locale, which is the common case and not an error.
    install_translator(app)
    # After the translator, which reads the system locale to pick a catalogue,
    # and before any widget, which reads the default to format its numbers.
    apply_number_locale()

    # Qt sets LC_NUMERIC from the user's locale, so "1.5" parses as 1 in a
    # decimal-comma locale. This existed for libmpv, whose option parser was
    # locale-sensitive; PyAV's is not, so the decoder no longer needs it. It is
    # kept because the change is process-wide and cheap to hold, not because
    # anything still depends on it — see MIGRATION_PYAV.md step 8.
    locale.setlocale(locale.LC_NUMERIC, "C")

    load_saved_theme(app)
    load_saved_font_size(app)

    win = MainWindow()
    win.setWindowIcon(app_icon)
    win.show()
    demo_launch = DemoLaunch(win) if args.command == "demo" else None
    if demo_launch is not None:
        QTimer.singleShot(0, demo_launch.start)
    elif args.command == "open":
        # Deferred so the window is mapped before scanning reports progress.
        QTimer.singleShot(0, lambda: win.open_path(args.path))

    if args.smoke_test and demo_launch is None:
        QTimer.singleShot(250, win.close)
    elif args.smoke_test:
        smoke_started = time.monotonic()
        # The harness sets this below its own timeout so this deadline fires
        # first and reports what the demo was still waiting for. A slow runner
        # needs a longer budget than a workstation, so it is not a constant.
        smoke_deadline = float(os.environ.get("AVIALSYNC_SMOKE_DEADLINE_S", "110"))

        def poll_demo_ready() -> None:
            panes = win.video_grid.panes
            videos_ready = (
                len(panes) == DEMO_VIDEO_COUNT
                and all(pane._media_loaded for pane in panes)
                and not win.video_load_state.pending
                and not win.video_load_state.active_probes
                and win.video_load_state.pane_initializing is None
            )
            data_ready = (
                len(win.plot_pane.channels) == DEMO_CHANNEL_COUNT
                and not win.import_state.pending
                and win.import_state.active_thread is None
            )
            if videos_ready and data_ready:
                win.close()
                return
            if time.monotonic() - smoke_started >= smoke_deadline:
                print(
                    "Demo smoke timed out: "
                    f"videos={len(panes)}/{DEMO_VIDEO_COUNT}, "
                    f"channels={len(win.plot_pane.channels)}/{DEMO_CHANNEL_COUNT}",
                    file=sys.stderr,
                )
                app.exit(2)
                return
            QTimer.singleShot(50, poll_demo_ready)

        QTimer.singleShot(50, poll_demo_ready)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
