"""CLI entry point."""

import argparse
import locale
import os
import sys
import time
from importlib.resources import files
from pathlib import Path

from avialsync import __version__

_CLI_SUBCOMMANDS = ("demo", "open", "plugin-check")


def _pending_cli_open_paths(argv: list[str]) -> set[Path]:
    """Resolve CLI argument paths so macOS startup ``QFileOpenEvent`` echoes are skipped."""
    resolved: set[Path] = set()
    for tok in argv:
        if not tok or tok.startswith("-"):
            continue
        try:
            resolved.add(Path(tok).resolve())
        except OSError:
            continue
    return resolved


def _resolve_finder_open_target(
    target: str,
    pending_cli_resolved: set[Path],
    *,
    command: str | None = None,
) -> Path | None:
    """Validate a macOS ``QFileOpenEvent`` target and suppress CLI ``NSProcessInfo`` echoes."""
    if not target:
        return None
    candidate = Path(target)
    if command in _CLI_SUBCOMMANDS and candidate.name in _CLI_SUBCOMMANDS:
        try:
            if not candidate.exists():
                return None
        except OSError:
            return None
    try:
        if not candidate.exists():
            return None
        resolved = candidate.resolve()
    except OSError:
        return None
    if resolved in pending_cli_resolved:
        pending_cli_resolved.discard(resolved)
        return None
    return candidate


def _normalize_launch_argv(argv: list[str]) -> list[str]:
    """Strip macOS Finder ``-psn_*`` tokens and promote bare existing paths to ``open``."""
    cleaned = [arg for arg in argv if not arg.startswith("-psn_")]
    if (
        len(cleaned) == 1
        and cleaned[0] not in ("demo", "open", "plugin-check")
        and not cleaned[0].startswith("-")
    ):
        try:
            exists = Path(cleaned[0]).exists()
        except OSError:
            exists = False
        if exists:
            return ["open", cleaned[0]]
    return cleaned


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the supported AvialSync command-line arguments."""
    cleaned = _normalize_launch_argv(argv)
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
    args = parser.parse_args(cleaned)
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


def _launch_gui(args: argparse.Namespace) -> int:
    """Construct the Qt application and main window and enter the event loop."""
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtGui import QFileOpenEvent, QIcon
    from PySide6.QtWidgets import QApplication

    from avialsync.demo import (
        DEMO_CHANNEL_COUNT,
        DEMO_VIDEO_COUNT,
        DemoLaunch,
        demo_rig_settled,
    )
    from avialsync.ui.i18n import install_translator
    from avialsync.ui.main_window import MainWindow
    from avialsync.ui.theme import load_saved_font_size, load_saved_theme
    from avialsync.ui.time_format import apply_number_locale

    app = QApplication(sys.argv[:1])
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
    # decimal-comma locale.
    locale.setlocale(locale.LC_NUMERIC, "C")

    load_saved_theme(app)
    load_saved_font_size(app)

    win = MainWindow()
    win.setWindowIcon(app_icon)
    pending_cli = _pending_cli_open_paths(sys.argv[1:])

    class _FinderFileOpenFilter(QObject):
        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            if event.type() == QEvent.Type.FileOpen and isinstance(event, QFileOpenEvent):
                resolved_target = _resolve_finder_open_target(
                    event.file(), pending_cli, command=args.command
                )
                if resolved_target is not None:
                    QTimer.singleShot(0, win, lambda p=resolved_target: win.open_path(p))
                return True
            return super().eventFilter(watched, event)

    file_open_filter = _FinderFileOpenFilter(app)
    app.installEventFilter(file_open_filter)

    win.show()
    demo_launch = (
        DemoLaunch(win, show_splash=not args.smoke_test) if args.command == "demo" else None
    )
    if demo_launch is not None:
        QTimer.singleShot(0, demo_launch, demo_launch.start)
    elif args.command == "open":
        # Deferred so the window is mapped before scanning reports progress.
        QTimer.singleShot(0, win, lambda: win.open_path(args.path))

    if args.smoke_test and demo_launch is None:
        QTimer.singleShot(250, win, win.close)
    elif args.smoke_test:
        smoke_started = time.monotonic()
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
                and len(win._pose_schemas) >= DEMO_VIDEO_COUNT
                and demo_rig_settled(win)
            )
            if videos_ready and data_ready:
                if demo_launch is not None:
                    demo_launch.shutdown()
                win.close()
                return
            if time.monotonic() - smoke_started >= smoke_deadline:
                cal = getattr(win, "_calibration_state", None)
                n_cal = len(getattr(cal, "cameras", ())) if cal is not None else 0
                n_props = len(win.props_app.store) if hasattr(win, "props_app") else 0
                jobs = [job.label for job in win._job_manager.jobs()]
                print(
                    "Demo smoke timed out: "
                    f"videos={len(panes)}/{DEMO_VIDEO_COUNT}, "
                    f"channels={len(win.plot_pane.channels)}/{DEMO_CHANNEL_COUNT}, "
                    f"poses={len(win._pose_schemas)}/{DEMO_VIDEO_COUNT}, "
                    f"cal={n_cal}/{DEMO_VIDEO_COUNT}, "
                    f"props={n_props}/1, "
                    f"jobs={jobs}",
                    file=sys.stderr,
                )
                app.exit(2)
                return
            QTimer.singleShot(50, win, poll_demo_ready)

        QTimer.singleShot(50, win, poll_demo_ready)
    code = int(app.exec())
    if args.smoke_test:
        from avialsync.ui.job_manager import drain_abandoned
        from avialsync.ui.video_pane import drain_abandoned_decoders

        drain_abandoned(timeout_ms=3000)
        drain_abandoned_decoders(timeout_ms=3000)
    return code


def main() -> None:
    os.environ.setdefault("PYTHONNOUSERSITE", "1")
    from avialsync.logging_setup import configure_logging, ensure_standard_streams

    ensure_standard_streams()
    args = _parse_args(sys.argv[1:])
    if args.command == "plugin-check":
        sys.exit(_plugin_check(args.path, args.output))

    configure_logging()
    try:
        code = _launch_gui(args)
    except Exception as exc:
        from avialsync.ui.feedback.startup_error import report_startup_failure

        report_startup_failure(exc)
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
