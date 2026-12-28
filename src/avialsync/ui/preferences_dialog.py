"""Preferences, generated from the schema.

There was no Preferences window at all. Real settings existed and were spread
across View-menu radio groups and five ``QSettings`` call sites, so nothing
could enumerate them, reset one, or report them.

The dialog is built from :data:`~avialsync.core.settings_schema.SETTINGS` rather
than laid out by hand, which is the point: adding a setting to the schema adds
its control, its help text, and its Reset button together, and none of the three
can be forgotten separately.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.settings_schema import SETTINGS, Setting, settings_by_group
from avialsync.ui.app_settings import app_settings
from avialsync.ui.i18n import tr

__all__ = ["PreferencesDialog", "read_setting", "write_setting", "settings_report"]


def _store() -> QSettings:
    return app_settings()


def read_setting(setting: Setting) -> Any:
    """Current value of *setting*, or its default.

    Coerced through the declared type: ``QSettings`` returns strings on some
    platforms and native types on others, and a bool that arrives as ``"false"``
    is otherwise true.
    """
    store = _store()
    if (
        setting.legacy_key
        and not store.contains(setting.key)
        and store.contains(setting.legacy_key)
    ):
        # Moved: adopt what the user chose under the old key, once.
        store.setValue(setting.key, store.value(setting.legacy_key))
    raw = store.value(setting.key, setting.default)
    if setting.kind is bool:
        if isinstance(raw, str):
            return raw.strip().lower() in {"true", "1", "yes"}
        return bool(raw)
    try:
        return setting.kind(raw)
    except (TypeError, ValueError):
        return setting.default


def write_setting(setting: Setting, value: Any) -> None:
    _store().setValue(setting.key, value)
    if setting.key.startswith("overlays/"):
        from avialsync.ui.pose_overlay_extras import invalidate_overlay_settings_cache
        from avialsync.ui.stimulus_blinker import invalidate_blinker_settings_cache

        invalidate_overlay_settings_cache()
        invalidate_blinker_settings_cache()


def settings_report(extra: Sequence[Setting] = ()) -> str:
    """Everything the application remembers, for Diagnostics and bug reports.

    Worth its weight the first time someone reports behaviour that turns out
    to be a preference they had changed and forgotten.

    **Two sections, because there are two kinds of stored state.** This
    used to list the nine declared settings and stop, while the application
    also persists window geometry, four splitter positions, the inspector tab,
    the recent-file list, every shortcut override, every saved workspace, and
    the plot's presentation mode. A report that omits them is exactly the wrong
    shape for its job: the thing causing the reported behaviour is more likely
    to be the remembered state nobody declared than the preference somebody
    did. So the declared settings are named with their defaults, and everything
    else stored under the same organisation is listed after them.
    """
    lines = ["[preferences]"]
    declared = set()
    for setting in (*SETTINGS, *extra):
        declared.add(setting.key)
        value = read_setting(setting)
        marker = "" if value == setting.default else "  (changed)"
        lines.append(f"{setting.key} = {value!r}{marker}")

    remembered = sorted(key for key in _store().allKeys() if key not in declared)
    lines.append("")
    lines.append("[remembered state]")
    if not remembered:
        lines.append("(nothing stored yet)")
    for key in remembered:
        lines.append(f"{key} = {_describe_stored(key)}")
    return "\n".join(lines)


#: Stored values that are opaque binary blobs. Printing the repr of a
#: ``QByteArray`` holding a window geometry fills the report with hex and hides
#: the keys around it; what a reader needs to know is that it is set.
_OPAQUE_SUFFIXES = ("geometry", "state", "splitter/content", "splitter/media")


def _describe_stored(key: str) -> str:
    """A one-line, readable rendering of an undeclared stored value."""
    value = _store().value(key)
    if value is None:
        return "(unset)"
    if any(key.endswith(suffix) or suffix in key for suffix in _OPAQUE_SUFFIXES):
        return f"<{type(value).__name__}, stored>"
    text = repr(value)
    return text if len(text) <= 120 else f"{text[:117]}…"


class PreferencesDialog(QDialog):
    """One tab per group, one row per declared setting."""

    #: Emitted with a key whenever a value changes, so the window can apply it
    #: immediately rather than on close.
    setting_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None, extra: Sequence[Setting] = ()) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Preferences"))
        #: The plugins' declared settings, namespaced (D-220).
        self._extra = tuple(extra)
        self.setMinimumWidth(520)
        self._editors: dict[str, QWidget] = {}

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        for group, entries in settings_by_group(self._extra).items():
            tabs.addTab(self._build_page(entries), tr(group))

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        reset_all = buttons.addButton(
            tr("Reset all to defaults"), QDialogButtonBox.ButtonRole.ResetRole
        )
        # Says what it will and will not touch. It resets the settings on this
        # dialog and nothing else -- not the window layout, the recent-file
        # list, saved workspaces, or shortcut overrides -- and a button called
        # "Reset all" that quietly means "reset these nine" is the kind of
        # thing a user only discovers by losing something.
        reset_all.setToolTip(
            tr(
                "Resets the settings on this dialog. Window layout, saved layouts, "
                "recent files and shortcut overrides are left alone."
            )
        )
        reset_all.setAccessibleDescription(reset_all.toolTip())
        reset_all.clicked.connect(self._reset_all)
        layout.addWidget(buttons)

    def _build_page(self, entries: list[Setting]) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        for setting in entries:
            row = QHBoxLayout()
            editor = self._build_editor(setting)
            self._editors[setting.key] = editor
            row.addWidget(editor, stretch=1)

            reset = QPushButton(tr("Reset"))
            reset.setToolTip(
                tr("Back to the default ({value})").format(value=repr(setting.default))
            )
            reset.setAccessibleName(
                tr("Reset {label} to its default").format(label=tr(setting.label))
            )
            reset.clicked.connect(lambda _checked, s=setting: self._reset(s))
            row.addWidget(reset)

            container = QWidget()
            container.setLayout(row)
            label = QLabel(tr(setting.label))
            if setting.help_text:
                # The reason, not just the name: a setting whose effect is not
                # obvious is one nobody dares change.
                label.setToolTip(tr(setting.help_text))
                container.setToolTip(tr(setting.help_text))
            form.addRow(label, container)

            if setting.help_text:
                note = QLabel(tr(setting.help_text))
                note.setWordWrap(True)
                note.setTextFormat(Qt.TextFormat.PlainText)
                note.setEnabled(False)
                form.addRow("", note)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def _build_editor(self, setting: Setting) -> QWidget:
        value = read_setting(setting)

        if setting.kind is bool:
            box = QCheckBox()
            box.setChecked(bool(value))
            box.setAccessibleName(tr(setting.label))
            box.toggled.connect(lambda checked, s=setting: self._store_value(s, checked))
            return box

        if setting.choices:
            combo = QComboBox()
            labels = setting.choice_labels or setting.choices
            for choice, label in zip(setting.choices, labels, strict=True):
                combo.addItem(tr(label), choice)
            index = combo.findData(str(value))
            if index >= 0:
                combo.setCurrentIndex(index)
            combo.setAccessibleName(tr(setting.label))
            combo.currentIndexChanged.connect(
                lambda _index, s=setting, editor=combo: self._store_value(s, editor.currentData())
            )
            return combo

        if setting.kind is str:
            field = QLineEdit(str(value))
            field.setAccessibleName(tr(setting.label))
            field.editingFinished.connect(
                lambda s=setting, editor=field: self._store_value(s, editor.text())
            )
            return field

        if setting.kind is float:
            float_spin = QDoubleSpinBox()
            float_spin.setRange(
                setting.minimum if setting.minimum is not None else 0,
                setting.maximum if setting.maximum is not None else 1_000_000,
            )
            float_spin.setValue(float(value))
            float_spin.setAccessibleName(tr(setting.label))
            float_spin.valueChanged.connect(lambda number, s=setting: self._store_value(s, number))
            return float_spin
        spin = QSpinBox()
        spin.setRange(
            int(setting.minimum if setting.minimum is not None else 0),
            int(setting.maximum if setting.maximum is not None else 1_000_000),
        )
        spin.setValue(int(value))
        spin.setAccessibleName(tr(setting.label))
        spin.valueChanged.connect(lambda number, s=setting: self._store_value(s, number))
        return spin

    # ── changing values ──────────────────────────────────────────────

    def _store_value(self, setting: Setting, value: Any) -> None:
        write_setting(setting, value)
        self.setting_changed.emit(setting.key)

    def _reset(self, setting: Setting) -> None:
        write_setting(setting, setting.default)
        self._reload(setting)
        self.setting_changed.emit(setting.key)

    def _reset_all(self) -> None:
        for setting in (*SETTINGS, *self._extra):
            write_setting(setting, setting.default)
            self._reload(setting)
            self.setting_changed.emit(setting.key)

    def _reload(self, setting: Setting) -> None:
        """Show the stored value without re-storing it."""
        editor = self._editors.get(setting.key)
        if editor is None:
            return
        value = read_setting(setting)
        blocked = editor.blockSignals(True)
        try:
            if isinstance(editor, QCheckBox):
                editor.setChecked(bool(value))
            elif isinstance(editor, QComboBox):
                index = editor.findData(str(value))
                if index >= 0:
                    editor.setCurrentIndex(index)
            elif isinstance(editor, QDoubleSpinBox):
                editor.setValue(float(value))
            elif isinstance(editor, QSpinBox):
                editor.setValue(int(value))
            elif isinstance(editor, QLineEdit):
                editor.setText(str(value))
        finally:
            editor.blockSignals(blocked)
