"""Regression coverage for Wave 2 Slice 1 audit fixes (menus, feedback, sync, import, dialogs)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QLineEdit, QScrollArea
from shiboken6 import isValid

from avialsync.core.errors import LoaderContractError, SourceOpenError
from avialsync.core.inspection import SourceInspection
from avialsync.core.pyramid import PyramidBuilder
from avialsync.core.settings_schema import Setting
from avialsync.core.timeline import TimeMap
from avialsync.engine.drop_worker import TIED_KEY
from avialsync.engine.export_worker import ReaderReference
from avialsync.engine.sync_worker import EventEvidenceSpec
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.trigger_csv import TriggerCSVSource
from avialsync.ui import about, diagnostics, recovery
from avialsync.ui.app_settings import app_settings
from avialsync.ui.batch_import_dialog import BatchImportDialog
from avialsync.ui.command_palette import CommandPalette
from avialsync.ui.controllers import alignment_controller, proxy_controller, session_controller
from avialsync.ui.feedback.jobs_panel import JobsPanel
from avialsync.ui.feedback.text_dialog import TextDialog
from avialsync.ui.import_report import ImportReportDialog
from avialsync.ui.import_wizard import ImportWizard
from avialsync.ui.main_window import MainWindow
from avialsync.ui.preferences_dialog import PreferencesDialog
from avialsync.ui.shortcut_overrides import remember_default
from avialsync.ui.shortcuts_dialog import ShortcutsDialog
from avialsync.ui.stimulus_grid_dialog import StimulusChannelOption, StimulusGridDialog
from avialsync.ui.stimulus_grid_rows import (
    GridRowsPanel,
    PictureRowOption,
    SensorGroupOption,
    StreamOption,
)
from avialsync.ui.sync_acceptance import collect_sync_evidence
from avialsync.ui.sync_wizard import SyncWizard
from avialsync.ui.trigger_dialog import TriggerEvidenceDialog


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    rec_dir = tmp_path / "recovery"
    rec_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(recovery, "recovery_dir", lambda: rec_dir)
    store = app_settings()
    store.clear()
    store.sync()
    yield
    store.clear()
    store.sync()


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5000)
    yield win
    if isValid(win):
        win.close()


def _fake_video_pane(
    media_path: str = "cam1.mp4",
    time_map: TimeMap | None = None,
    on_open: list[str] | None = None,
) -> SimpleNamespace:
    """Minimal headless VideoPane stand-in covering Player.seek and VideoGrid.shutdown."""
    ns = SimpleNamespace(
        media_path=media_path,
        time_map=time_map if time_map is not None else TimeMap(0.0, 0.0),
        _frame_times=np.array([0.0, 0.04, 0.08]),
        _source_bounds=(0.0, 0.08),
        _is_vfr=False,
        _master_has_footage=True,
        has_media=False,
        is_seeking=False,
        file_loaded=None,
        has_footage_at_master=lambda _t: True,
        frame_record_at=lambda _t: (0, 0.0),
        seek=lambda *_a, **_k: None,
        play=lambda: None,
        pause=lambda: None,
        close=lambda: None,
        deleteLater=lambda: None,
        set_frame_times=lambda _ft: None,
        set_source_bounds=lambda _b: None,
        set_vfr=lambda _v: None,
        set_has_footage=lambda _v: None,
    )

    def _open(p: str) -> None:
        ns.media_path = p
        if on_open is not None:
            on_open.append(p)

    ns.open = _open
    return ns


def test_proxy_finished_attaches_in_place_without_adding_second_pane(
    window: MainWindow, tmp_path: Path
) -> None:
    """S1-01: Open Proxy switches the target camera pane's media_path in-place."""
    opened_paths: list[str] = []
    pane = _fake_video_pane("cam1.mp4", TimeMap(2.5, 12.0), on_open=opened_paths)
    window.video_grid._paths.append("cam1.mp4")
    window.video_grid.panes.append(pane)  # type: ignore[arg-type]
    try:
        proxy_file = tmp_path / "cam1_proxy.mp4"
        proxy_controller.on_proxy_finished(window, str(proxy_file), "cam1.mp4")
        assert window.notifications.action_label == "Open Proxy"

        window.notifications.action_button.click()

        assert window.video_grid.pane_paths() == ["cam1.mp4"]
        assert pane.media_path == str(proxy_file)
        assert opened_paths == [str(proxy_file)]
        assert pane.time_map.offset == pytest.approx(2.5)
        assert pane.time_map.drift_ms_per_hour == pytest.approx(12.0)
    finally:
        window.video_grid.panes.clear()
        window.video_grid._paths.clear()


def test_feedback_recoveries_per_job_cancel_and_copied_confirmation(
    window: MainWindow, qtbot
) -> None:
    """S1-02, S1-14, S1-15: Recovery buttons, scoped task cancel, per-job cancel, TextDialog."""
    located: list[bool] = []
    window._feedback.report_failure(
        SourceOpenError("missing file"),
        recoveries={"locate": lambda: located.append(True)},
    )
    assert window.notifications.action_label == "Locate file…"
    window.notifications.action_button.click()
    assert located == [True]

    window._feedback.report_failure(LoaderContractError("bad chunk"))
    assert window.notifications.action_label == "Copy diagnostics"
    assert window.notifications.secondary_action_button.isVisible()
    assert window.notifications.secondary_action_button.text() == "Open log"
    window.notifications.clear_all()

    # Active-bar cancel only invokes the active cancel callback when provided.
    active_cancelled: list[bool] = []
    all_cancelled: list[bool] = []

    def _fake_cancel_all() -> None:
        all_cancelled.append(True)

    monkeypatch_cancel = window._job_manager.cancel_all
    window._job_manager.cancel_all = _fake_cancel_all  # type: ignore[method-assign]
    try:
        window._active_cancel = lambda: active_cancelled.append(True)
        window.activity_bar.begin("Exporting")
        window._cancel_active_task()
        assert active_cancelled == [True]
        assert all_cancelled == []
    finally:
        window._job_manager.cancel_all = monkeypatch_cancel  # type: ignore[method-assign]

    # JobsPanel per-row Cancel button
    per_job: list[bool] = []
    panel = JobsPanel()
    qtbot.addWidget(panel)
    panel.refresh(
        [("Long export", "running", 2.4)], cancel_callbacks=[lambda: per_job.append(True)]
    )
    btn = panel._table.cellWidget(0, 3)
    assert btn is not None
    btn.click()  # type: ignore[attr-defined]
    assert per_job == [True]

    # TextDialog Copied! feedback
    td = TextDialog("Diagnostics", "sample body")
    qtbot.addWidget(td)
    td.copy_button.click()
    assert td.copy_button.text() == "Copied!"


def test_trigger_dialog_ns_active_low_live_preview_and_zero_train_guard(
    qtbot, tmp_path: Path
) -> None:
    """S1-03: Non-hinted DAQ lines, ns scale, active-low pulse preview, and 0-train guard."""
    csv_path = tmp_path / "daq_ns.csv"
    # Active-low 5.0 -> 0.0 pulses at 10 ms and 30 ms in nanoseconds (50 Hz)
    lines = ["time_ns,din0"]
    for i in range(50):
        t_ns = i * 1_000_000  # 1 ms steps
        low_pulse = i in (10, 11, 30, 31)
        lines.append(f"{t_ns},{0.0 if low_pulse else 5.0}")
    csv_path.write_text("\n".join(lines), encoding="utf-8")

    suggestions = TriggerCSVSource.suggest_trains(csv_path)
    assert suggestions and suggestions[0]["time_unit"] == "ns"
    assert suggestions[0]["trains"][0]["column"] == "din0"
    dlg = TriggerEvidenceDialog(csv_path, suggestions[0], ["/rig_a/cam.mp4", "/rig_b/cam.mp4"])
    qtbot.addWidget(dlg)
    assert dlg._units.currentData() == "ns"
    targets_combo = dlg._table.cellWidget(0, 4)
    assert isinstance(targets_combo, QComboBox)
    labels = [targets_combo.itemText(i) for i in range(1, targets_combo.count())]
    assert len(set(labels)) == 2 and any("rig_a" in lbl for lbl in labels)
    thresh_spin: Any = dlg._table.cellWidget(0, 6)
    active_low_chk: Any = dlg._table.cellWidget(0, 8)
    thresh_spin.setValue(2.5)
    active_low_chk.setChecked(True)
    detected_item = dlg._table.item(0, 9)
    assert detected_item is not None and "2 pulses" in detected_item.text()
    assert dlg.config()["trains"][0]["active_low"] is True
    use_chk: Any = dlg._table.cellWidget(0, 0)
    use_chk.setChecked(False)
    assert dlg._ok_button.isEnabled() is False and dlg._ok_button.toolTip() != ""


def test_sync_wizard_live_preview_reverts_on_cancel_and_discovers_pending_rows(
    window: MainWindow, qtbot, tmp_path: Path
) -> None:
    """S1-06 & S1-10: Pending sensor rows reach sync evidence; live preview reverts cleanly."""
    cache_dir = tmp_path / "pyr"
    cache_dir.mkdir()
    t = np.arange(100, dtype=np.float64) * 0.01
    PyramidBuilder(cache_dir, "ttl_hidden").build_and_save(t, (t * 10).astype(int) % 2)
    window._sensor_cache_dirs["daq.csv"] = cache_dir
    window.plot_pane._pending_rows.append((cache_dir, "ttl_hidden", TimeMap(), "daq.csv", False))

    cam_frames = np.arange(30, dtype=np.float64) / 30.0
    window._video_frame_times["cam1.mp4"] = cam_frames
    pane = _fake_video_pane("cam1.mp4", TimeMap(0.0, 0.0))
    window.video_grid._paths.append("cam1.mp4")
    window.video_grid.panes.append(pane)  # type: ignore[arg-type]
    try:
        refs, targets = collect_sync_evidence(window)
        assert any(getattr(r, "channel_id", "") == "ttl_hidden" for r in refs)
        assert any(t_spec.source_id == "cam1.mp4" for t_spec in targets)

        wizard = SyncWizard(refs, targets, window)
        qtbot.addWidget(wizard)
        wizard._mode_combo.setCurrentIndex(wizard._mode_combo.findData("manual"))
        cam_idx = next(i for i, s in enumerate(wizard._targets) if s.source_id == "cam1.mp4")
        wizard._target_combo.setCurrentIndex(cam_idx)
        wizard._manual_offset.setValue(1.25)
        wizard._preview()
        assert wizard.proposal is not None

        live_btn = wizard._live_preview_toggle
        assert live_btn is not None
        live_btn.setChecked(True)
        assert pane.time_map.offset == pytest.approx(1.25)
        assert window.document.is_dirty is False
        assert window.accepted_alignment_records() == ()

        wizard.reject()
        assert pane.time_map.offset == pytest.approx(0.0)
    finally:
        window.video_grid.panes.clear()
        window.video_grid._paths.clear()

    # LandmarkPanel duplicate guard, remove button enablement, and double-click seek
    lm_specs = [EventEvidenceSpec("a", np.arange(5.0)), EventEvidenceSpec("b", np.arange(5.0))]
    lm_wiz = SyncWizard([], lm_specs, visual_references=lm_specs)
    qtbot.addWidget(lm_wiz)
    panel = lm_wiz._landmarks
    assert panel._remove_btn.isEnabled() is False
    panel.reference_time.setValue(1.5)
    panel.target_time.setValue(2.5)
    panel.add_pair()
    panel.add_pair()  # duplicate must be ignored
    assert len(panel.pairs()) == 1
    seeks: list[float] = []
    lm_wiz.seek_requested.connect(seeks.append)
    panel._seek_row(0, 0)
    assert seeks == [pytest.approx(1.5)]


def test_nudge_alignment_moves_single_sensor_when_no_video_loaded(
    window: MainWindow, tmp_path: Path
) -> None:
    """Nudge alignment steps a sole loaded sensor by one sample interval."""
    cache_dir = tmp_path / "sensor_nudge"
    cache_dir.mkdir()
    t = np.arange(200, dtype=np.float64) * 0.01
    PyramidBuilder(cache_dir, "ch0").build_and_save(t, np.sin(t))
    window._on_import_finished("/tmp/sole_sensor.csv", str(cache_dir), ["ch0"], (0.0, 1.99), None)

    alignment_controller.nudge_alignment(window, +1)

    offset, _drift = window._recorded_mappings["/tmp/sole_sensor.csv"]
    assert offset == pytest.approx(0.01)


def test_menus_save_in_place_recovery_protection_and_empty_state_buttons(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1-04, S1-05, S1-12, S1-16: Ampersand escaping, Save vs Save As, recovery & EmptyState."""
    assert window._act_edit_rois.text() == "Arena ROIs && Masks…"
    assert CommandPalette._label_for(window._act_edit_rois) == "Edit — Arena ROIs & Masks…"
    assert window._act_review_workflow.property("av_category") == "Help"
    assert window._act_shortcuts.property("av_category") == "Help"
    all_labels = {a.text() for a in window._all_actions}
    assert {"System", "Dark", "Light", "UTC", "Save Session As…", "Open Folder…"} <= all_labels
    es = window.empty_state
    assert es.open_videos_button.action is window._act_open_video
    assert es.open_data_button.action is window._act_open_sensor
    assert es.open_folder_button.action is not None
    for b in (es.open_videos_button, es.open_data_button, es.open_folder_button, es.demo_button):
        assert b.minimumWidth() == 250 and b.maximumWidth() == 250
    assert es.recover_button.minimumWidth() == 250 and es.recover_button.isHidden()
    recovery.write_recovery({"rois": {"cam1.mp4": [{"id": "arena"}]}}, None)
    assert not recovery.is_empty_state({"rois": {"cam1.mp4": [{"id": "arena"}]}})
    assert session_controller.note_pending_recovery(window) is True
    assert not es.recover_button.isHidden()
    session_controller.reset_session(window)
    assert window.session_runtime.pending_recovery is None
    assert recovery.read_recovery() is not None
    recovery.clear_recovery()
    saved_targets: list[Path] = []
    monkeypatch.setattr(
        window, "_start_session_save", lambda p, is_autosave=False: saved_targets.append(p)
    )

    def _forbid_dialog(*_a: object, **_k: object) -> tuple[str, str]:
        raise AssertionError("Save must not prompt when path set")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", _forbid_dialog)
    existing_avv = tmp_path / "trial.avv"
    window.session_runtime.path = existing_avv
    session_controller.save_session(window)
    assert saved_targets == [existing_avv]


def test_preferences_qlineedit_reset_diagnostics_probing_citation_and_import_report(
    qtbot,
) -> None:
    """S1-07, S1-15: Preferences QLineEdit reset, diagnostics measuring, BibTeX, ImportReport."""
    str_setting = Setting(
        key="plugins/demo/label",
        label="Demo plugin label",
        group="Plugins",
        default="initial_value",
        kind=str,
    )
    dlg = PreferencesDialog(extra=(str_setting,))
    qtbot.addWidget(dlg)
    editor = dlg._editors["plugins/demo/label"]
    assert isinstance(editor, QLineEdit)
    editor.setText("modified_value")
    dlg._store_value(str_setting, "modified_value")
    dlg._reset(str_setting)
    assert editor.text() == "initial_value"

    probing_text = diagnostics.format_diagnostics(
        {"hwdec": {}, "disk_speed_mbps": 0.0, "probing": True}
    )
    assert "HW decode: measuring…" in probing_text and "Disk speed: measuring…" in probing_text
    cite = about.citation_text()
    assert "Plain-text citation" in cite and "@software{" in cite and "cff-version:" in cite
    rep = ImportReportDialog(SourceInspection(path=r"C:\rig\mouse01\pose_tracks.csv"))
    qtbot.addWidget(rep)
    assert rep.windowTitle() == "Import Report — pose_tracks.csv"
    assert rep.findChildren(QScrollArea) == []


def test_shortcuts_dialog_preserves_multi_shortcuts_filters_and_resets_all(qtbot) -> None:
    """S1-08: Multi-shortcut restoration, search filter, and Reset all."""
    act = QAction("Set A/B in-point")
    act.setProperty("av_category", "Marking")
    act.setShortcuts([QKeySequence("["), QKeySequence("I")])
    remember_default(act)

    other = QAction("Open Videos…")
    other.setProperty("av_category", "File")
    other.setShortcut(QKeySequence("Ctrl+Shift+V"))
    remember_default(other)

    dlg = ShortcutsDialog({"Marking": [act], "File": [other]})
    qtbot.addWidget(dlg)
    dlg._search.setText("videos")
    assert dlg._table.isRowHidden(0) is True and dlg._table.isRowHidden(1) is False
    dlg._search.setText("")
    cell0 = dlg._table.item(0, 1)
    assert cell0 is not None
    cell0.setText("Ctrl+Alt+I")
    assert [s.toString() for s in act.shortcuts()] == ["Ctrl+Alt+I"]
    dlg._reset_all()
    assert [s.toString() for s in act.shortcuts()] == ["[", "I"]
    assert "/" in cell0.text()


def test_import_wizard_skip_rows_iana_zones_and_unparseable_blocking(qtbot, tmp_path: Path) -> None:
    """S1-09 & Field UX: Preamble skip_rows, full IANA timezones, and strict OK blocking."""
    csv_text = "# acquisition: neuropixels\n# session: 42\ntime,ch0\n0.00,1.5\n0.10,2.5\n"
    csv_path = tmp_path / "preamble.csv"
    csv_path.write_text(csv_text, encoding="utf-8")

    wiz = ImportWizard(csv_path, csv_text.encode("utf-8"))
    qtbot.addWidget(wiz)
    wiz._skip_rows_spin.setValue(2)
    assert wiz._headers == ["time", "ch0"]
    assert wiz._ok_button.isEnabled() is True
    cfg = wiz.config()
    assert cfg["skip_rows"] == 2

    loader = CSVLoader()
    loader.open(csv_path, cfg)
    loaded_times = [float(t) for chunk_t, _ in loader.read_chunks("ch0") for t in chunk_t]
    assert loaded_times == pytest.approx([0.0, 0.1])

    # Full IANA zones + search filter
    assert wiz._tz_combo.findData("US/Mountain") >= 0
    assert wiz._tz_combo.findData("America/Denver") >= 0

    # Unparseable time column blocks OK
    bad_text = "time,v\nnot_a_timestamp,1.0\nalso_bad,2.0\n"
    bad_wiz = ImportWizard(tmp_path / "bad.csv", bad_text.encode("utf-8"))
    qtbot.addWidget(bad_wiz)
    bad_wiz._tz_combo.setCurrentIndex(bad_wiz._tz_combo.findData("UTC"))
    assert bad_wiz._ok_button.isEnabled() is False
    assert "does not parse" in bad_wiz._validation_label.text().lower()

    # Invalid ISO anchor date blocks OK with specific message
    tod_text = "time,v\n10:30:00,1.0\n10:30:01,2.0\n"
    tod_wiz = ImportWizard(tmp_path / "tod.csv", tod_text.encode("utf-8"))
    qtbot.addWidget(tod_wiz)
    tod_wiz._tz_combo.setCurrentIndex(tod_wiz._tz_combo.findData("UTC"))
    tod_wiz._anchor_chk.setChecked(True)
    tod_wiz._anchor_date.setText("2026-99-99")
    assert tod_wiz._ok_button.isEnabled() is False
    assert "yyyy-mm-dd" in tod_wiz._validation_label.text().lower()


def test_batch_import_buttons_and_tied_notice(qtbot, tmp_path: Path) -> None:
    """S1-11: BatchImportDialog Load/Skip All + TIED_KEY ambiguity notice."""
    cands = [
        (tmp_path / "a.csv", CSVLoader, None),
        (tmp_path / "ambig.csv", CSVLoader, {TIED_KEY: ["CSV", "Pose"]}),
    ]
    batch = BatchImportDialog(cands)
    qtbot.addWidget(batch)
    assert not batch._conflict_notice.isHidden()
    assert "1" in batch._conflict_notice.text()
    assert len(batch.get_selections()) == 1
    batch.clear_all()
    assert batch.get_selections() == []
    batch.select_all()
    assert len(batch.get_selections()) == 1


def test_stimulus_grid_batch_buttons_and_band_disabling(qtbot, tmp_path: Path) -> None:
    """Field UX: StimulusGridDialog Select/Clear all, stale status clear, clips band disable."""

    class _DummyReader:
        def coverage(self) -> tuple[float, float]:
            return 0.0, 5.0

        def query(self, _s: float, _e: float, max_points: int):
            xs = np.linspace(0.0, 5.0, min(10, max_points))
            return xs, xs, xs, np.zeros(len(xs), dtype=bool)

        def available_sample_at(self, t: float):
            return (0, t)

    ref = ReaderReference(tmp_path, "stim")
    fake_pic_src: Any = SimpleNamespace(path="cam1.mp4")
    pic = PictureRowOption("cam1.mp4", "cam1", fake_pic_src, 16 / 9)
    grp = SensorGroupOption("sensor:daq", "DAQ", (StreamOption("stim", ref, (255, 0, 0)),), True)
    rows_panel = GridRowsPanel([pic], [grp])
    fake_reader: Any = _DummyReader()
    stim_opt = StimulusChannelOption("stim", ref, fake_reader, "sensor:daq")
    stim_dlg = StimulusGridDialog([stim_opt], rows=rows_panel)
    qtbot.addWidget(stim_dlg)
    stim_dlg.set_events((1.0, 2.0, 3.0))
    assert len(stim_dlg.selected_events()) == 3
    assert "Found 3 events" in stim_dlg.scan_status.text()
    stim_dlg.clear_selected_events()
    assert stim_dlg.selected_events() == ()
    stim_dlg.select_all_events()
    assert len(stim_dlg.selected_events()) == 3
    stim_dlg.threshold_spin.setValue(1.2)
    assert stim_dlg.scan_status.text() == ""
    stim_dlg.export_mode_combo.setCurrentIndex(stim_dlg.export_mode_combo.findData("clips"))
    band_item = rows_panel.tree.topLevelItem(1)
    assert band_item is not None
    assert not bool(band_item.flags() & Qt.ItemFlag.ItemIsEnabled)
