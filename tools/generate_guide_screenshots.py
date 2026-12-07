"""Capture the annotated screenshots used by the user guide and tutorials.

Every image here boxes the controls its step actually uses, because a picture of
a nine-field dialog does not tell anyone which field the sentence beside it is
talking about.

Run with ``conda run -n avialsync python tools/generate_guide_screenshots.py``.
Do **not** set ``QT_QPA_PLATFORM=offscreen`` — see ``tools/screenshot_kit.py``.

Builds short synthetic camera, sensor, and strobe inputs in a temporary
directory, so these are reproducible from a clean clone and never touch private
field data (AGENTS.md rule 5).
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QWidget

from avialsync.core.triggers import TriggerKind
from avialsync.engine.importer import ImportWorker
from avialsync.engine.trigger_worker import TriggerReadWorker
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.tracking_loader import TrackingLoader
from avialsync.loaders.trigger_csv import LEVEL, TriggerCSVSource
from avialsync.loaders.video_standard import VideoStandardLoader
from avialsync.ui.batch_import_dialog import BatchImportDialog
from avialsync.ui.camera_timing_dialog import CameraTimingDialog
from avialsync.ui.import_wizard import ImportWizard
from avialsync.ui.main_window import MainWindow
from avialsync.ui.sync_wizard import SyncWizard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from screenshot_kit import (  # noqa: E402
    capture,
    pin_appearance,
    pin_layout,
    settle,
    wait_until,
    write_synthetic_sync_fixture,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = REPOSITORY_ROOT / "docs" / "_static" / "screenshots"


def _load_session(window: MainWindow, app: QApplication, session: Path) -> None:
    """Open the sample video and signal through the ordinary code paths."""
    video = session / "camera_1.mp4"
    loader = VideoStandardLoader()
    loader.open(video, {})
    window._on_video_opened(str(video), loader, str(video))
    pane = window.video_grid.panes[-1]
    wait_until(
        app,
        lambda: pane.surface._buffer is not None,
        "the first decoded video frame",
    )
    settle(app)

    # ImportWorker takes the loader *class* and a config dict, in that order.
    csv_path = session / "signal_base.csv"
    worker = ImportWorker(csv_path, {}, CSVLoader)
    worker.finished.connect(
        lambda p, c, ch, b, i: window._on_import_finished(p, c, ch, b, i)  # noqa: PLW0108
    )
    worker.run()
    settle(app)

    trigger_path = session / "frame_triggers.csv"
    trigger_config = {
        "time_column": "t",
        "trains": [
            {
                "id": "cam_strobe",
                "column": "cam_strobe",
                "kind": str(TriggerKind.FRAME_STROBE),
                "mode": LEVEL,
                "target": "",
            }
        ],
    }
    trigger_worker = TriggerReadWorker(TriggerCSVSource(), trigger_path, trigger_config)
    trigger_worker.finished.connect(
        lambda results: window._on_trigger_trains_read(str(trigger_path), results)
    )
    window._trigger_configs[str(trigger_path)] = trigger_config
    trigger_worker.run()
    settle(app)


def generate(out_dir: Path = DEFAULT_OUTPUT_DIR) -> None:
    """Write guide screenshots from synthetic inputs in a temporary directory."""
    with tempfile.TemporaryDirectory(prefix="avialsync-guide-screenshots-") as scratch:
        session = write_synthetic_sync_fixture(Path(scratch))
        _generate(out_dir, session)


def _generate(out_dir: Path, session: Path) -> None:
    inst = QApplication.instance()
    app = inst if isinstance(inst, QApplication) else QApplication(sys.argv)
    pin_appearance(app)
    out_dir.mkdir(parents=True, exist_ok=True)

    window = MainWindow()
    window.resize(1280, 860)
    window.show()
    QCursor.setPos(QPoint(10, 10))
    settle(app)
    pin_layout(window)
    settle(app)
    _load_session(window, app, session)
    window.transport.set_status("Ready")
    settle(app)

    try:
        _capture_all(window, app, out_dir, session)
        _capture_batch_import(window, app, out_dir, session)
        _capture_camera_timing(window, app, out_dir, session)
        _capture_messages(window, app, out_dir, session)
    finally:
        # Ownership is explicit: each pane owns a decode thread, and Qt aborts
        # if one is still running when its QThread is destroyed. A failure
        # mid-capture must not turn into a crash that hides the real error.
        window.close()
        settle(app)
    print(f"Wrote guide screenshots to {out_dir}")


def _capture_messages(window: MainWindow, app: QApplication, out_dir: Path, session: Path) -> None:
    """Show the Messages tab with a few generated rig messages in it.

    The fixtures carry no prose of their own: the generated Open Ephys session's
    ``sync_messages.txt`` holds clock-sync lines, and the tab rightly shows none
    of them. So the store is fed the way ``tests/test_messages.py`` feeds it, and
    the messages are worded and attributed to a file called ``synthetic_rig_log``
    so the image says for itself that nobody's recording wrote them.
    """
    from avialsync.core.messages import Message

    window.message_store.set_source_messages(
        str(session / "synthetic_rig_log.txt"),
        (
            Message(text="Generated example: these lines were written for this image."),
            Message(text="trial 1: stimulus on", time=0.5, channel="MessageCenter"),
            Message(text="trial 1: reward delivered", time=1.6, channel="MessageCenter"),
            Message(text="trial 2: stimulus on", time=2.7, channel="MessageCenter"),
            Message(text="trial 2: no response", time=3.5, channel="MessageCenter"),
        ),
    )
    window._left_tabs.setCurrentWidget(window.message_panel)
    # The message text is the last column; at the inspector's usual width it is
    # scrolled off the right edge, and the image would show times and a source
    # but not a single message.
    window.resizeDocks([window.inspector_dock], [640], Qt.Orientation.Horizontal)
    window.setFocus()
    settle(app)
    capture(
        window,
        out_dir / "guide_messages_tab.png",
        [window.message_panel._notes, window.message_panel._table],
        numbered=True,
        crop=window._left_tabs,
    )
    window._left_tabs.setCurrentIndex(0)
    window.message_store.clear()
    pin_layout(window)
    settle(app)


def _capture_all(window: MainWindow, app: QApplication, out_dir: Path, session: Path) -> None:
    """Write each annotated capture in turn."""
    info = _video_info_widget(window)

    # --- Offsets and drift, on the source itself -----------------------
    if info is not None:
        # Behind each card's Timing disclosure (D-175); open it for the shot.
        info.timing.set_open(True)
        settle(app)
        capture(
            window,
            out_dir / "guide_offset_fields.png",
            [info.offset_spin, info.drift_spin],
            numbered=True,
        )

    # --- Under the videos: flagging a frame, snapshot -------------------
    # Both buttons live on the view toolbar beneath the video grid, not on
    # Transport or the Data Streams strip they used to sit on.
    toolbar = window.view_toolbar
    capture(
        window,
        out_dir / "guide_flag_and_snapshot.png",
        [toolbar.flag_button, toolbar.snapshot_button],
        numbered=True,
    )

    transport = window.transport
    capture(
        window,
        out_dir / "guide_ab_range.png",
        [transport._ab_in_btn, transport._ab_out_btn],
        numbered=True,
    )

    # --- The import wizard, field by field -----------------------------
    import_path = session / "signal_base.csv"
    with import_path.open("rb") as handle:
        preview = handle.read(64 * 1024)
    wizard = ImportWizard(import_path, preview)
    wizard.show()
    wizard.setFocus()
    settle(app)
    capture(
        wizard,
        out_dir / "guide_import_structure.png",
        [wizard._has_headers_cb, wizard._sep_combo, wizard._time_col_combo, wizard._units_table],
        numbered=True,
    )
    capture(
        wizard,
        out_dir / "guide_import_time_format.png",
        [wizard._fmt_combo, wizard._unit_combo],
        numbered=True,
    )
    capture(
        wizard,
        out_dir / "guide_import_timezone.png",
        [wizard._tz_combo, (wizard._anchor_chk, wizard._anchor_date)],
        numbered=True,
    )
    capture(
        wizard,
        out_dir / "guide_import_sentinels.png",
        [wizard._sentinel_combo, wizard._euro_chk],
        numbered=True,
    )
    wizard.close()
    settle(app)

    # --- The synchronization wizard, field by field --------------------
    # No `exec` monkeypatch any more: the wizard is shown without blocking, so
    # that it can be read against the window it is asking about (D-108). It
    # used to need patching out or this script would stop here forever.
    window._open_sync_wizard()
    settle(app)
    wizards = window.findChildren(SyncWizard)
    if wizards:
        sync_wizard = wizards[0]
        sync_wizard.setFocus()
        settle(app)
        _select_by_text(sync_wizard._reference_combo, "cam_strobe")
        sync_wizard._use_all_times_chk.setChecked(False)
        capture(
            sync_wizard,
            out_dir / "guide_sync_evidence.png",
            [sync_wizard._reference_combo, sync_wizard._target_combo],
            numbered=True,
        )
        _select_by_text(sync_wizard._reference_combo, "TTL")
        settle(app)
        capture(
            sync_wizard,
            out_dir / "guide_sync_ttl_threshold.png",
            [sync_wizard._threshold, sync_wizard._use_all_times_chk, sync_wizard._recorded_strobe],
            numbered=True,
        )
        _select_by_text(sync_wizard._reference_combo, "cam_strobe")
        # The fitting choices sit behind More… (D-176); open it for the shots.
        sync_wizard.steps.more_toggle.setChecked(True)
        settle(app)
        sync_wizard._strategy_combo.setCurrentIndex(sync_wizard._strategy_combo.findData("auto"))
        sync_wizard._scroll.ensureWidgetVisible(sync_wizard._strategy_combo)
        settle(app)
        capture(
            sync_wizard,
            out_dir / "guide_sync_strategy.png",
            [sync_wizard._strategy_combo, sync_wizard._precision_requirement],
            numbered=True,
        )
        sync_wizard._mode_combo.setCurrentIndex(sync_wizard._mode_combo.findData("manual"))
        sync_wizard._drift_toggle.setChecked(True)
        sync_wizard._scroll.ensureWidgetVisible(sync_wizard._manual_fields)
        settle(app)
        capture(
            sync_wizard,
            out_dir / "guide_sync_manual.png",
            [sync_wizard._manual_offset, sync_wizard._manual_drift, sync_wizard._manual_button],
            numbered=True,
        )
        sync_wizard._mode_combo.setCurrentIndex(sync_wizard._mode_combo.findData("events"))
        _select_by_text(sync_wizard._reference_combo, "cam_strobe")
        sync_wizard.steps.more_toggle.setChecked(False)
        sync_wizard._scroll.verticalScrollBar().setValue(0)
        settle(app)
        sync_wizard._preview_button.click()
        wait_until(
            app,
            lambda: sync_wizard._thread is None,
            "the synchronization preview",
        )
        if sync_wizard.proposal is None:
            raise RuntimeError(f"Synchronization preview failed: {sync_wizard._summary.text()}")
        settle(app)
        ok_btn = sync_wizard._buttons.button(QDialogButtonBox.StandardButton.Ok)
        cancel_btn = sync_wizard._buttons.button(QDialogButtonBox.StandardButton.Cancel)
        capture(
            sync_wizard,
            out_dir / "guide_sync_preview_accept.png",
            [sync_wizard._status, ok_btn],
            numbered=True,
        )
        sync_wizard.resize(760, 560)
        sync_wizard.steps.more_toggle.setChecked(True)
        settle(app)
        capture(
            sync_wizard,
            out_dir / "guide_sync_small_screen.png",
            [sync_wizard._pages.tabBar(), (cancel_btn, ok_btn)],
            numbered=True,
        )
        sync_wizard.close()
        settle(app)
        # Introduce visual pairs in a fresh dialog: changing the method after
        # a TTL preview correctly retains a marked stale plot, which distracts
        # from the controls this tutorial step is explaining.
        window._open_sync_wizard()
        landmarks_wizard = window._sync_wizard
        if landmarks_wizard is None:
            raise RuntimeError("The visual-event alignment dialog did not open.")
        landmarks_wizard.resize(1060, 720)
        landmarks_wizard._mode_combo.setCurrentIndex(
            landmarks_wizard._mode_combo.findData("landmarks")
        )
        landmarks_wizard.steps.more_toggle.setChecked(False)
        landmarks_wizard._scroll.ensureWidgetVisible(landmarks_wizard._landmarks)
        settle(app)
        capture(
            landmarks_wizard, out_dir / "guide_sync_landmarks.png", [landmarks_wizard._landmarks]
        )
        landmarks_wizard.close()
        settle(app)


def _capture_batch_import(
    window: MainWindow, app: QApplication, out_dir: Path, session: Path
) -> None:
    """Capture the BatchImportDialog drop-review table with role routing."""
    pose_csv = session / "camera_1_DLC.csv"
    lines = [
        "scorer,DLC,DLC,DLC,DLC,DLC,DLC",
        "bodyparts,snout,snout,snout,paw,paw,paw",
        "coords,x,y,likelihood,x,y,likelihood",
        *(f"{idx},{160 + idx},{180},{0.98},{210 + idx},{215},{0.96}" for idx in range(30)),
    ]
    pose_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    video_path = session / "camera_1.mp4"
    dialog = BatchImportDialog(
        [
            (video_path, VideoStandardLoader, {}),
            (session / "signal_base.csv", CSVLoader, {}),
            (
                pose_csv,
                TrackingLoader,
                {"role": "overlay2d", "overlay_video": str(video_path)},
            ),
        ],
        window,
        video_paths=[str(video_path)],
        registry=window._registry,
    )
    try:
        dialog.resize(1060, 300)
        dialog._table.setColumnWidth(2, 230)
        dialog.show()
        settle(app)
        capture(dialog, out_dir / "guide_batch_import_review.png")
    finally:
        dialog.close()
        pose_csv.unlink(missing_ok=True)
        settle(app)


def _capture_camera_timing(
    window: MainWindow, app: QApplication, out_dir: Path, session: Path
) -> None:
    """Capture Align -> Align Camera Frame Timings inspecting a detected CSV sidecar."""
    timing_csv = session / "camera_1_timestamps.csv"
    rows = ["frame_number,timestamp"]
    frame_no = 0
    for stored_idx in range(120):
        if stored_idx in (41, 87):
            frame_no += 1  # simulate two dropped hardware exposures
        rows.append(f"{frame_no},{frame_no / 30.0:.6f}")
        frame_no += 1
    timing_csv.write_text("\n".join(rows) + "\n", encoding="utf-8")
    dialog = CameraTimingDialog(window)
    try:
        dialog.resize(620, 360)
        dialog.show()
        wait_until(
            app,
            lambda: dialog._probed_timing is not None,
            "the camera frame-timing sidecar probe",
        )
        settle(app)
        capture(
            dialog,
            out_dir / "guide_camera_timing_dialog.png",
            [dialog.camera_combo, dialog.source_combo, dialog._file_row_widget, dialog.unit_combo],
            numbered=True,
        )
    finally:
        dialog.close()
        timing_csv.unlink(missing_ok=True)
        settle(app)


def _select_by_text(combo, fragment: str) -> None:
    """Select the first evidence choice whose label contains *fragment*."""
    for index in range(combo.count()):
        if fragment in combo.itemText(index):
            combo.setCurrentIndex(index)
            return
    raise RuntimeError(f"No synchronization evidence choice contains {fragment!r}.")


def _video_info_widget(window: MainWindow):
    """Return the sidebar's per-video widget, whatever its concrete class."""
    for child in window.sidebar.findChildren(QWidget):
        if hasattr(child, "offset_spin") and hasattr(child, "drift_spin"):
            return child
    return None


if __name__ == "__main__":
    generate()
