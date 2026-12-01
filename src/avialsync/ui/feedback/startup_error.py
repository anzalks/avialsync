"""Startup crash logging and plain-language fallback dialog for desktop installs."""

from __future__ import annotations

import datetime
import os
import sys
import traceback
from pathlib import Path

from avialsync.logging_setup import startup_log_path


def write_startup_crash_log(exc: BaseException, log_path: Path | None = None) -> Path | None:
    """Append a timestamped traceback for *exc* to ``startup.log`` and return its path."""
    target = log_path or startup_log_path()
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    entry = f"\n=== AvialSync startup failure ({stamp}) ===\n{formatted}\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(entry)
        return target
    except OSError:
        return None


def report_startup_failure(exc: BaseException, *, show_dialog: bool | None = None) -> Path | None:
    """Record a fatal startup exception and show a diagnostic dialog on desktop launches."""
    written = write_startup_crash_log(exc)
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    if sys.stderr is not None:
        try:
            sys.stderr.write(formatted)
            sys.stderr.flush()
        except OSError:
            pass

    if show_dialog is None:
        headless = (
            os.environ.get("QT_QPA_PLATFORM") == "offscreen"
            or bool(os.environ.get("AVIALSYNC_SMOKE_DEADLINE_S"))
            or not getattr(sys, "frozen", False)
        )
        show_dialog = not headless
    if not show_dialog:
        return written

    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        from avialsync.ui.i18n import tr

        app = QApplication.instance() or QApplication(sys.argv[:1])
        _ = app
        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(tr("AvialSync Could Not Start"))
        box.setAccessibleName(tr("AvialSync startup error dialog"))
        box.setAccessibleDescription(
            tr("Reports an unexpected startup failure and where the diagnostic log was saved.")
        )
        summary = tr("AvialSync encountered an unexpected error during startup.")
        if written is not None:
            summary += "\n\n" + tr("Diagnostic log saved to:\n{path}").format(path=written)
        box.setText(summary)
        box.setDetailedText(formatted)
        box.exec()
    except Exception as dialog_exc:  # noqa: BLE001 - record dialog failure without masking original exit
        write_startup_crash_log(dialog_exc, written)
    return written
