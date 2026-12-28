"""Non-modal dialogs for active VideoAnalyzerPlugin execution and Rule 8 proposal review."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtGui import QShowEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.analyzer_api import PropMotionProposal, VideoAnalyzerPlugin
from avialsync.core.settings_schema import Setting
from avialsync.ui.accessibility import apply_accessibility
from avialsync.ui.i18n import tr
from avialsync.ui.preferences_dialog import read_setting, write_setting

if TYPE_CHECKING:
    from avialsync.ui.analyzer_host import AnalyzerHost

__all__ = ["PropProposalReviewDialog", "VideoAnalyzerDialog"]


class VideoAnalyzerDialog(QDialog):
    """Choose an enabled VideoAnalyzerPlugin, target cameras, span, and settings."""

    def __init__(self, host: AnalyzerHost, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._current_settings: tuple[Setting, ...] = ()
        self._setting_editors: dict[str, QWidget] = {}
        self.camera_checks: dict[str, QCheckBox] = {}
        self.setModal(False)
        self.setWindowTitle(tr("Run Video Tracker / Analyzer"))
        self.setAccessibleName(tr("Run Video Tracker or Analyzer dialog"))
        self.setMinimumWidth(460)

        root = QVBoxLayout(self)
        self._build_top_form(root)
        self._build_camera_section(root)
        self._build_settings_area(root)
        self._build_footer(root)
        self.resize(640, 650)
        self.refresh()

    def _build_top_form(self, root: QVBoxLayout) -> None:
        form = QFormLayout()
        self.plugin_combo = QComboBox(self)
        self.plugin_combo.setAccessibleName(tr("Video analyzer plugin"))
        self.plugin_combo.setAccessibleDescription(
            tr("Choose the video tracking or analysis plugin to execute in the background.")
        )
        self.plugin_combo.currentIndexChanged.connect(self._rebuild_settings_form)
        form.addRow(tr("Analyzer"), self.plugin_combo)

        self.span_combo = QComboBox(self)
        self.span_combo.addItem(tr("Full video span"), "full")
        self.span_combo.addItem(tr("Active A–B loop range"), "ab")
        self.span_combo.setAccessibleName(tr("Analysis time span"))
        self.span_combo.setAccessibleDescription(
            tr("Analyze the entire video recording or restrict to the active A–B loop.")
        )
        form.addRow(tr("Time span"), self.span_combo)
        root.addLayout(form)

        self.span_hint = QLabel("", self)
        self.span_hint.setWordWrap(True)
        root.addWidget(self.span_hint)

    def _build_camera_section(self, root: QVBoxLayout) -> None:
        cam_header = QLabel(tr("Target cameras:"), self)
        root.addWidget(cam_header)
        self._camera_box = QWidget(self)
        self._camera_layout = QVBoxLayout(self._camera_box)
        self._camera_layout.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._camera_box)

    def _build_settings_area(self, root: QVBoxLayout) -> None:
        self._settings_scroll = QScrollArea(self)
        self._settings_scroll.setWidgetResizable(True)
        self._settings_scroll.setMinimumHeight(260)
        self._settings_scroll.setAccessibleName(tr("Analyzer plugin settings"))
        self._settings_page = QWidget(self._settings_scroll)
        self._settings_form = QFormLayout(self._settings_page)
        self._settings_scroll.setWidget(self._settings_page)
        root.addWidget(self._settings_scroll, stretch=1)

    def _build_footer(self, root: QVBoxLayout) -> None:
        self.status_label = QLabel(
            tr("Outputs import automatically when the background job finishes."), self
        )
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        row = QHBoxLayout()
        row.addStretch(1)
        self.run_btn = QPushButton(tr("Run Analyzer"), self)
        self.run_btn.setAccessibleName(self.run_btn.text())
        self.run_btn.setAccessibleDescription(
            tr("Start the selected video analyzer as a background task.")
        )
        self.close_btn = QPushButton(tr("Close"), self)
        self.close_btn.setAccessibleName(self.close_btn.text())
        self.close_btn.setAccessibleDescription(tr("Close the analyzer dialog."))
        row.addWidget(self.run_btn)
        row.addWidget(self.close_btn)
        root.addLayout(row)

        self.run_btn.clicked.connect(self._on_run_clicked)
        self.close_btn.clicked.connect(self.close)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        apply_accessibility(self)

    def selected_plugin_class(self) -> type[VideoAnalyzerPlugin] | None:
        data = self.plugin_combo.currentData()
        if isinstance(data, type) and issubclass(data, VideoAnalyzerPlugin):
            return data
        return None

    def selected_cameras(self) -> list[str]:
        return [cam for cam, chk in self.camera_checks.items() if chk.isChecked()]

    def use_ab_range(self) -> bool:
        return bool(self.span_combo.currentData() == "ab")

    def refresh(self) -> None:
        """Refresh discovered analyzers, open camera checkboxes, and A–B availability."""
        prev_cls = self.selected_plugin_class()
        analyzers = self._host.window.registry.analyzers()
        self.plugin_combo.blockSignals(True)
        self.plugin_combo.clear()
        for cls in analyzers:
            self.plugin_combo.addItem(tr(cls.display_name()), cls)
        if prev_cls is not None:
            idx = self.plugin_combo.findData(prev_cls)
            if idx >= 0:
                self.plugin_combo.setCurrentIndex(idx)
        self.plugin_combo.blockSignals(False)

        self._rebuild_cameras()
        self._refresh_span_state()
        self._rebuild_settings_form()
        self._sync_run_enablement()

    def _rebuild_cameras(self) -> None:
        prev_unchecked = {cam for cam, chk in self.camera_checks.items() if not chk.isChecked()}
        while self._camera_layout.count():
            item = self._camera_layout.takeAt(0)
            if item is not None:
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
        self.camera_checks.clear()
        for path in self._host.window.video_grid.pane_paths():
            chk = QCheckBox(Path(path).name, self._camera_box)
            chk.setChecked(path not in prev_unchecked)
            chk.setAccessibleName(tr("Analyze camera {name}").format(name=Path(path).name))
            chk.setAccessibleDescription(path)
            chk.toggled.connect(lambda _on: self._sync_run_enablement())
            self._camera_layout.addWidget(chk)
            self.camera_checks[path] = chk

    def _refresh_span_state(self) -> None:
        ab = self._host.window.transport.ab_range()
        model = self.span_combo.model()
        if isinstance(model, QStandardItemModel) and model.rowCount() >= 2:
            ab_item = model.item(1)
            if ab_item is not None:
                ab_item.setEnabled(ab is not None)
        if ab is None:
            if self.span_combo.currentData() == "ab":
                self.span_combo.setCurrentIndex(0)
            self.span_hint.setText(
                tr("Set loop in and out points (I and O) to enable A–B range analysis.")
            )
        else:
            self.span_hint.setText(
                tr("Active A–B loop: {start:.3f} s – {end:.3f} s").format(start=ab[0], end=ab[1])
            )

    def _rebuild_settings_form(self) -> None:
        while self._settings_form.rowCount():
            self._settings_form.removeRow(0)
        self._setting_editors.clear()
        cls = self.selected_plugin_class()
        self._current_settings = cls.settings() if cls is not None else ()
        if not self._current_settings:
            note = QLabel(tr("This analyzer declares no configurable settings."), self)
            self._settings_form.addRow(note)
            return
        for setting in self._current_settings:
            editor = _make_setting_editor(setting, self._settings_page)
            self._setting_editors[setting.key] = editor
            lbl = QLabel(tr(setting.label), self._settings_page)
            if setting.help_text:
                lbl.setToolTip(tr(setting.help_text))
                editor.setToolTip(tr(setting.help_text))
            self._settings_form.addRow(lbl, editor)

    def collect_settings(self) -> dict[str, object]:
        """Read current editor values, persist preferences, and return the settings dict."""
        values: dict[str, object] = {}
        for setting in self._current_settings:
            editor = self._setting_editors.get(setting.key)
            val = _read_editor_value(setting, editor)
            write_setting(setting, val)
            values[setting.key] = val
            short = setting.key.rsplit("/", 1)[-1]
            values.setdefault(short, val)
        return values

    def _sync_run_enablement(self) -> None:
        has_plugin = self.selected_plugin_class() is not None
        has_cams = bool(self.selected_cameras())
        ready = has_plugin and has_cams
        self.run_btn.setEnabled(ready)
        if not has_plugin:
            self.run_btn.setToolTip(tr("No video analyzer plugin is available."))
        elif not has_cams:
            self.run_btn.setToolTip(tr("Tick at least one target camera to run the analyzer."))
        else:
            self.run_btn.setToolTip(self.run_btn.accessibleDescription())

    def _on_run_clicked(self) -> None:
        cls = self.selected_plugin_class()
        cams = self.selected_cameras()
        if cls is None or not cams:
            return
        settings = self.collect_settings()
        self._host.start_analysis(
            cls,
            cameras=cams,
            use_ab_range=self.use_ab_range(),
            settings=settings,
        )
        apply_accessibility(self)


def _make_setting_editor(setting: Setting, parent: QWidget) -> QWidget:
    val = read_setting(setting)
    desc = tr(setting.help_text) if setting.help_text else tr(setting.label)
    if setting.kind is bool:
        chk = QCheckBox(parent)
        chk.setChecked(bool(val))
        chk.setAccessibleName(tr(setting.label))
        chk.setAccessibleDescription(desc)
        return chk
    if setting.choices:
        combo = QComboBox(parent)
        labels = setting.choice_labels or setting.choices
        for choice, label in zip(setting.choices, labels, strict=True):
            combo.addItem(tr(str(label)), choice)
        idx = combo.findData(val)
        if idx < 0:
            idx = combo.findData(str(val))
        if idx >= 0:
            combo.setCurrentIndex(idx)
        combo.setAccessibleName(tr(setting.label))
        combo.setAccessibleDescription(desc)
        return combo
    if setting.kind is int:
        spin = QSpinBox(parent)
        lo = int(setting.minimum) if setting.minimum is not None else -1_000_000
        hi = int(setting.maximum) if setting.maximum is not None else 1_000_000
        spin.setRange(lo, hi)
        spin.setValue(int(val))
        spin.setAccessibleName(tr(setting.label))
        spin.setAccessibleDescription(desc)
        return spin
    if setting.kind is float:
        dspin = QDoubleSpinBox(parent)
        dlo = float(setting.minimum) if setting.minimum is not None else -1_000_000.0
        dhi = float(setting.maximum) if setting.maximum is not None else 1_000_000.0
        dspin.setRange(dlo, dhi)
        dspin.setDecimals(3)
        dspin.setValue(float(val))
        dspin.setAccessibleName(tr(setting.label))
        dspin.setAccessibleDescription(desc)
        return dspin
    line = QLineEdit(str(val), parent)
    line.setAccessibleName(tr(setting.label))
    line.setAccessibleDescription(desc)
    return line


def _read_editor_value(setting: Setting, editor: QWidget | None) -> object:
    if isinstance(editor, QCheckBox):
        return bool(editor.isChecked())
    if isinstance(editor, QComboBox):
        return editor.currentData()
    if isinstance(editor, QSpinBox):
        return int(editor.value())
    if isinstance(editor, QDoubleSpinBox):
        return float(editor.value())
    if isinstance(editor, QLineEdit):
        return editor.text()
    return read_setting(setting)


class PropProposalReviewDialog(QDialog):
    """Non-modal Rule 8 review window for analyzer/optical prop motion proposals."""

    def __init__(
        self,
        proposals: Sequence[PropMotionProposal],
        on_apply: Callable[[tuple[PropMotionProposal, ...]], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._proposals = tuple(proposals)
        self._on_apply = on_apply
        self.checks: list[QCheckBox] = []
        self.setModal(False)
        self.setWindowTitle(tr("Review Prop Motion Proposals"))
        self.setAccessibleName(tr("Review Prop Motion Proposals dialog"))
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        intro = QLabel(
            tr(
                "Review the video-derived motion evidence below. Nothing changes on any "
                "physical prop until you choose Apply Proposal (Undo restores prior state)."
            ),
            self,
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        for prop in self._proposals:
            text = f"{prop.prop_name} ({prop.kind}) — {prop.summary}"
            chk = QCheckBox(text, self)
            chk.setChecked(True)
            chk.setAccessibleName(
                tr("Accept motion proposal for {name}").format(name=prop.prop_name)
            )
            chk.setAccessibleDescription(prop.summary)
            chk.toggled.connect(lambda _on: self._sync_apply_btn())
            root.addWidget(chk)
            self.checks.append(chk)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.apply_btn = QPushButton(tr("Apply Proposal"), self)
        self.apply_btn.setAccessibleName(self.apply_btn.text())
        self.apply_btn.setAccessibleDescription(
            tr("Commit checked prop motion proposals as undoable commands.")
        )
        self.dismiss_btn = QPushButton(tr("Dismiss"), self)
        self.dismiss_btn.setAccessibleName(self.dismiss_btn.text())
        self.dismiss_btn.setAccessibleDescription(tr("Close without changing any physical prop."))
        btn_row.addWidget(self.apply_btn)
        btn_row.addWidget(self.dismiss_btn)
        root.addLayout(btn_row)

        self.apply_btn.clicked.connect(self._accept_selected)
        self.dismiss_btn.clicked.connect(self.close)
        self._sync_apply_btn()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        apply_accessibility(self)

    def _sync_apply_btn(self) -> None:
        ready = any(chk.isChecked() for chk in self.checks)
        self.apply_btn.setEnabled(ready)
        self.apply_btn.setToolTip(
            self.apply_btn.accessibleDescription()
            if ready
            else tr("Tick at least one proposal above to apply.")
        )

    def _accept_selected(self) -> None:
        chosen = tuple(
            prop for prop, chk in zip(self._proposals, self.checks, strict=True) if chk.isChecked()
        )
        if chosen:
            self._on_apply(chosen)
        self.close()
