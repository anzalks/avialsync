"""Open an NWB file, local or a DANDI asset by its address, the ordinary way."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from avialsync.core.errors import FileUnreadableError
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def _ask_location(window: MainWindow) -> str:
    """A local NWB file or folder, or a DANDI asset URL; empty when cancelled."""
    from avialsync.ui.export_destinations import default_recording_folder

    start_dir = str(default_recording_folder(window))
    dialog = QDialog(window)
    dialog.setWindowTitle(window._act_open_nwb.text().rstrip("…"))
    dialog.setAccessibleName(tr("Open NWB"))
    field = QLineEdit(dialog)
    field.setPlaceholderText(tr("A .nwb file, .nwb.zarr folder, or a DANDI asset URL"))
    field.setAccessibleName(tr("NWB file, folder, or DANDI asset URL"))
    browse_file = QPushButton(tr("Browse File…"), dialog)
    browse_file.setAccessibleName(tr("Choose a local NWB file"))
    browse_folder = QPushButton(tr("Open Folder (.nwb.zarr)…"), dialog)
    browse_folder.setAccessibleName(tr("Choose a local NWB Zarr folder"))

    def choose_file() -> None:
        path, _ = QFileDialog.getOpenFileName(
            dialog, tr("Open NWB"), start_dir, tr("NWB files (*.nwb);;All files (*)")
        )
        if path:
            field.setText(path)

    def choose_folder() -> None:
        folder = QFileDialog.getExistingDirectory(
            dialog, tr("Open NWB Folder (.nwb.zarr)"), start_dir
        )
        if folder:
            field.setText(folder)

    browse_file.clicked.connect(choose_file)
    browse_folder.clicked.connect(choose_folder)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel, dialog
    )
    open_btn = buttons.button(QDialogButtonBox.StandardButton.Open)
    open_btn.setEnabled(False)
    open_btn.setToolTip(tr("Enter a DANDI URL or choose a local NWB file or folder."))

    def _sync_open_enabled(text: str) -> None:
        ready = bool(text.strip())
        open_btn.setEnabled(ready)
        open_btn.setToolTip(
            "" if ready else tr("Enter a DANDI URL or choose a local NWB file or folder.")
        )

    field.textChanged.connect(_sync_open_enabled)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    row = QHBoxLayout()
    row.addWidget(field, 1)
    row.addWidget(browse_file)
    row.addWidget(browse_folder)
    hint = QLabel(
        tr(
            "Example: https://api.dandiarchive.org/api/assets/<asset-id>/download/ "
            "or a local .nwb / .nwb.zarr path"
        ),
        dialog,
    )
    hint.setWordWrap(True)
    layout = QVBoxLayout(dialog)
    layout.addWidget(
        QLabel(tr("Open a local NWB file or Zarr folder, or stream one from DANDI by its address:"))
    )
    layout.addLayout(row)
    layout.addWidget(hint)
    layout.addWidget(buttons)
    dialog.resize(580, dialog.sizeHint().height())
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return ""
    return field.text().strip()


def open_nwb(window: MainWindow) -> None:
    """Open a local NWB directly; register a DANDI address's link as a background job."""
    location = _ask_location(window)
    if not location:
        return
    if "://" not in location:
        window.open_path(Path(location).expanduser())
        return
    from avialsync.engine.dandi_worker import DANDILinkWorker

    worker = DANDILinkWorker(location)

    def report_error(message: str) -> None:
        window.report_failure(FileUnreadableError(message), doing=tr("Opening NWB from DANDI"))

    def configure(_thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(lambda path: window.open_path(Path(path)), window))
        worker.error.connect(on_ui_thread(report_error, window))

    window._run_job(worker, label=tr("Opening NWB from DANDI"), configure=configure)
