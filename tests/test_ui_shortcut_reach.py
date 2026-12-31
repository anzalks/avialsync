"""Every transport shortcut must reach the playhead from anywhere in the window.

The failure this guards is a user report of keys that work "not always": Qt
offers each key to the focused widget as a ``ShortcutOverride`` before running a
window shortcut, and editors accept that offer. One click into a spin box, a
combo, or the timecode field and playback control went dead until focus moved
somewhere else — with nothing on screen to say why.

The matrix is generated rather than listed, so a widget added later, or a
shortcut added later, is covered without anyone remembering to extend this file.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent, QValidator
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from avialsync.ui.main_window import MainWindow

#: Keys that must drive the playhead no matter what holds focus.
PLAYHEAD_KEYS: tuple[tuple[str, Qt.Key, Qt.KeyboardModifier], ...] = (
    ("Space", Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier),
    ("Left", Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier),
    ("Right", Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier),
    ("Home", Qt.Key.Key_Home, Qt.KeyboardModifier.NoModifier),
    ("End", Qt.Key.Key_End, Qt.KeyboardModifier.NoModifier),
    ("Comma", Qt.Key.Key_Comma, Qt.KeyboardModifier.NoModifier),
    ("Period", Qt.Key.Key_Period, Qt.KeyboardModifier.NoModifier),
    ("Shift+Left", Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier),
    ("Shift+Right", Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier),
)

#: The J/K/L shuttle. Ordinary text, so these are reclaimed only from a field
#: that would have refused the character anyway.
SHUTTLE_KEYS: tuple[tuple[str, Qt.Key], ...] = (
    ("J", Qt.Key.Key_J),
    ("K", Qt.Key.Key_K),
    ("L", Qt.Key.Key_L),
)


@pytest.fixture()
def window(qtbot) -> MainWindow:
    main = MainWindow()
    qtbot.addWidget(main)
    main.resize(1200, 800)
    main.show()
    qtbot.waitExposed(main)
    return main


def _focusable(window: MainWindow) -> list[QWidget]:
    """Return every visible widget a click could put focus into."""
    return [
        widget
        for widget in window.findChildren(QWidget)
        if widget.focusPolicy() != Qt.FocusPolicy.NoFocus and widget.isVisible()
    ]


def _fires(
    window: MainWindow, widget: QWidget, key: Qt.Key, modifier: Qt.KeyboardModifier
) -> bool | None:
    """Return whether pressing *key* with *widget* focused triggers any shortcut.

    ``None`` means the widget would not take focus, so there is nothing to test
    on it — it can never be the thing swallowing a key. Reported rather than
    skipped: a ``pytest.skip`` here would abandon the whole matrix at the first
    such widget, which is how this test first passed while checking nothing.

    Watches the actions themselves rather than their effects: what matters is
    that the binding survived the focus widget, not what its handler then does.
    """
    app = QApplication.instance()
    assert isinstance(app, QApplication)

    widget.setFocus(Qt.FocusReason.MouseFocusReason)
    app.processEvents()
    if not widget.hasFocus():
        return None

    hits: list[str] = []
    connections = []
    for action in window._all_actions:
        connections.append(action.triggered.connect(lambda *_, a=action: hits.append(a.text())))
    try:
        QTest.keyClick(app.focusWidget() or widget, key, modifier)
        app.processEvents()
    finally:
        for action, connection in zip(window._all_actions, connections, strict=True):
            action.triggered.disconnect(connection)
    return bool(hits)


def test_the_window_registers_the_shuttle_letters(window: MainWindow) -> None:
    """The reservation reads its letters from the bindings, not a second list."""
    assert {"j", "k", "l"} <= window._letter_shortcuts


@pytest.mark.parametrize(("name", "key", "modifier"), PLAYHEAD_KEYS)
def test_playhead_keys_reach_the_playhead_from_every_focusable_widget(
    window: MainWindow, name: str, key: Qt.Key, modifier: Qt.KeyboardModifier
) -> None:
    """No widget in the window may swallow a playhead key.

    Generated over every focusable widget, so a control added later is covered
    without this file being touched.
    """
    dead: list[str] = []
    probed = 0
    for widget in _focusable(window):
        if not widget.isEnabled():
            continue
        result = _fires(window, widget, key, modifier)
        if result is None:
            continue
        probed += 1
        if not result:
            dead.append(type(widget).__name__)

    assert probed >= 5, f"only {probed} widgets took focus; the matrix is not being exercised"
    assert not dead, f"{name} was swallowed by: {sorted(set(dead))}"


@pytest.mark.parametrize(("name", "key"), SHUTTLE_KEYS)
def test_shuttle_letters_survive_fields_that_cannot_hold_a_letter(
    window: MainWindow, name: str, key: Qt.Key
) -> None:
    """A numeric field discards letters, so it must not eat the shuttle keys.

    Restricted to fields whose own validator rejects the character: a field that
    genuinely accepts letters keeps them, which is what stops this stealing the
    first keystroke of an annotation label.
    """
    from avialsync.ui.main_window import _editor_rejects_text

    dead: list[str] = []
    probed = 0
    for widget in _focusable(window):
        if not widget.isEnabled() or not _editor_rejects_text(widget, name.lower()):
            continue
        result = _fires(window, widget, key, Qt.KeyboardModifier.NoModifier)
        if result is None:
            continue
        probed += 1
        if not result:
            dead.append(type(widget).__name__)

    assert probed >= 1, "no letter-rejecting editor was probed; the matrix is not being exercised"
    assert not dead, f"{name} was swallowed by: {sorted(set(dead))}"


def test_a_field_that_accepts_letters_keeps_them(window: MainWindow) -> None:
    """The reservation must not steal the first keystroke of ordinary typing."""
    from PySide6.QtWidgets import QLineEdit

    from avialsync.ui.main_window import _editor_rejects_text

    free_text = QLineEdit(window)
    assert free_text.validator() is None
    assert not _editor_rejects_text(free_text, "j")
    assert not _editor_rejects_text(free_text, "k")


def test_the_timecode_field_accepts_everything_the_app_writes_into_it(
    window: MainWindow,
) -> None:
    """The validator must not reject the clock's own output, UTC suffix included."""
    from avialsync.ui.time_format import TimeDisplayMode, format_time

    validator = window.transport._time_edit.validator()
    assert validator is not None

    for mode in TimeDisplayMode:
        for seconds, epoch in ((0.0, 0.0), (3661.5, 0.0), (-12.25, 0.0), (5.196, 1782053691.824)):
            text = format_time(seconds, mode, epoch)
            state, _, _ = validator.validate(text, len(text))
            assert state == QValidator.State.Acceptable, f"{mode.name} wrote unacceptable {text!r}"


def test_the_timecode_field_refuses_a_letter_that_is_a_shortcut(window: MainWindow) -> None:
    validator = window.transport._time_edit.validator()
    assert validator is not None
    for letter in ("j", "k", "l"):
        state, _, _ = validator.validate(f"00:00:0{letter}", 8)
        assert state == QValidator.State.Invalid


# -- A held key must not repeat an action that toggles -----------------


#: The only actions where holding the key down *is* the gesture. Everything
#: else must fire once per press, however long the key is held.
HOLD_TO_SCAN = frozenset(
    {
        "Step back 1 frame",
        "Step forward 1 frame",
        "Jump back 1 second",
        "Jump forward 1 second",
        "Plot zoom in",
        "Plot zoom out",
    }
)


def _hold(window: MainWindow, key: Qt.Key, repeats: int = 5) -> None:
    """Press *key* and let it auto-repeat *repeats* times, as holding it would.

    ``QTest.keyClick`` cannot express this: it offers no way to set the
    autorepeat flag, so every event it synthesises reads as a fresh press and
    the bug is invisible to it. The events are therefore built directly --
    ``QKeyEvent``'s ``autorep`` argument is the entire subject of the test --
    and delivered the way Qt delivers a real key, the ``ShortcutOverride``
    offer first and then the press.
    """
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    for index in range(repeats + 1):
        for event_type in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            event = QKeyEvent(event_type, key, Qt.KeyboardModifier.NoModifier, " ", index > 0, 1)
            QApplication.sendEvent(app.focusWidget() or window, event)
        app.processEvents()


def test_holding_space_toggles_playback_exactly_once(window: MainWindow) -> None:
    """Holding Space must not flap play/pause for as long as the key is down.

    ``QAction.autoRepeat`` defaults to True, so each OS key repeat re-ran the
    "Play / Pause" handler -- which *toggles* -- tens of times a second, and
    playback ended up started or stopped according to where the parity fell.
    It read as machine-specific because the Windows keyboard repeat delay and
    rate are per-machine settings, so whether a normal press produced a second
    trigger at all varied by machine.

    The cause is the action, not the event filter: ``_reserve_playhead_key``
    decides *who* receives the key, and a bare window with no focus widget and
    no filter at all repeated identically.
    """
    toggles: list[bool] = []
    window.transport.play_toggled.connect(toggles.append)

    _hold(window, Qt.Key.Key_Space, repeats=5)

    assert toggles == [True], f"one held press produced {len(toggles)} toggles: {toggles}"


def test_no_action_inherits_qts_autorepeat_default(window: MainWindow) -> None:
    """Qt's ``autoRepeat = True`` must never be picked up by accident.

    Checked over every registered action rather than the handful that were
    wrong, so a binding added later is covered without this file being touched.
    A new hold-to-scan action is a deliberate edit to ``HOLD_TO_SCAN``.
    """
    repeating = {action.text() for action in window._all_actions if action.autoRepeat()}

    assert repeating == set(HOLD_TO_SCAN)


# -- Populated multi-modal workspace shortcut & focus-release matrix ----


@pytest.fixture()
def populated_window(qtbot, tmp_path):
    """A workspace populated with video, 2P imaging, and multi-channel sensor cards."""
    import numpy as np
    import tifffile
    from shiboken6 import isValid

    from avialsync.loaders.csv_loader import CSVLoader
    from avialsync.loaders.imaging_loader import TIFFImagingLoader
    from tests.util_pyav_fixtures import cfr_times, write_video

    vid = tmp_path / "cam.mp4"
    write_video(vid, frame_times=cfr_times(20, fps=10.0))
    tif = tmp_path / "plane.tif"
    tifffile.imwrite(
        tif, np.arange(8 * 24 * 32, dtype=np.uint16).reshape(8, 24, 32), photometric="minisblack"
    )
    csv_path = tmp_path / "signals.csv"
    csv_path.write_text(
        "time,ch_a,ch_b\n0.0,1.0,2.0\n0.5,1.5,2.5\n1.0,2.0,3.0\n1.5,0.5,1.5\n",
        encoding="utf-8",
    )

    main = MainWindow()
    qtbot.addWidget(main)
    main.resize(1280, 820)
    main.show()
    qtbot.waitExposed(main)
    main._load_video(vid)
    main.load_imaging(tif, TIFFImagingLoader, {"fps": 4.0})
    main._start_data_import(
        csv_path,
        CSVLoader,
        pre_config={
            "auto_resolved": True,
            "time_column": "time",
            "time_unit": "s",
            "selected_channels": ["ch_a", "ch_b"],
        },
    )
    qtbot.waitUntil(
        lambda: (
            bool(main.video_grid.pane_paths())
            and bool(main.imaging_pane.source_paths())
            and main.imaging_pane._image is not None
            and len(main.plot_pane.channels) >= 2
            and not main.import_state.pending
        ),
        timeout=10_000,
    )
    yield main
    if isValid(main):
        main.player.set_playing(False)
        main.imaging_pane.shutdown()
        main.plot_pane.clear_sources()
        main.close()


def test_playhead_keys_reach_across_populated_workspace_widgets(
    populated_window: MainWindow,
) -> None:
    """Every dynamically created widget in a loaded session must yield playhead shortcuts."""
    from avialsync.ui.transport import TimelineOverview

    lane_owned = {Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End}
    dead: list[tuple[str, str]] = []
    probed_widgets = 0
    for widget in _focusable(populated_window):
        if not widget.isEnabled():
            continue
        counted = False
        for name, key, modifier in PLAYHEAD_KEYS:
            if (
                isinstance(widget, TimelineOverview)
                and modifier == Qt.KeyboardModifier.NoModifier
                and key in lane_owned
            ):
                continue
            result = _fires(populated_window, widget, key, modifier)
            if result is None:
                break
            counted = True
            if not result:
                dead.append((name, f"{type(widget).__name__}({widget.accessibleName()})"))
        if counted:
            probed_widgets += 1

    assert probed_widgets >= 15, f"expected >= 15 populated widgets, got {probed_widgets}"
    assert not dead, f"Populated widgets swallowed playhead keys: {dead}"


def test_single_key_shortcuts_survive_trees_combos_and_readonly_views(
    populated_window: MainWindow,
) -> None:
    """Channel trees, non-editable combos, and numeric fields must not eat single-key shortcuts."""
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QComboBox,
        QPlainTextEdit,
        QTextEdit,
    )

    expected = {"j", "k", "l", "i", "o", "m", "[", "]", "+", "-", "?", *"123456789"}
    assert expected <= populated_window._letter_shortcuts

    app = QApplication.instance()
    assert isinstance(app, QApplication)

    key_for_char: dict[str, tuple[Qt.Key, Qt.KeyboardModifier]] = {
        "j": (Qt.Key.Key_J, Qt.KeyboardModifier.NoModifier),
        "k": (Qt.Key.Key_K, Qt.KeyboardModifier.NoModifier),
        "l": (Qt.Key.Key_L, Qt.KeyboardModifier.NoModifier),
        "i": (Qt.Key.Key_I, Qt.KeyboardModifier.NoModifier),
        "o": (Qt.Key.Key_O, Qt.KeyboardModifier.NoModifier),
        "m": (Qt.Key.Key_M, Qt.KeyboardModifier.NoModifier),
        "[": (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.NoModifier),
        "]": (Qt.Key.Key_BracketRight, Qt.KeyboardModifier.NoModifier),
        "1": (Qt.Key.Key_1, Qt.KeyboardModifier.NoModifier),
    }

    candidates = [
        w
        for w in _focusable(populated_window)
        if w.isEnabled()
        and (
            (isinstance(w, QAbstractItemView) and w.state() != QAbstractItemView.State.EditingState)
            or (isinstance(w, QComboBox) and not w.isEditable())
            or (isinstance(w, (QTextEdit, QPlainTextEdit)) and w.isReadOnly())
        )
    ]
    assert any(isinstance(w, QAbstractItemView) for w in candidates), "channel tree must be probed"
    assert any(isinstance(w, QComboBox) for w in candidates), "combo boxes must be probed"

    dead: list[tuple[str, str]] = []
    for widget in candidates:
        for label, (qt_key, mod) in key_for_char.items():
            res = _fires(populated_window, widget, qt_key, mod)
            if res is False:
                dead.append((label, f"{type(widget).__name__}({widget.accessibleName()})"))
    assert not dead, f"Single-key shortcuts swallowed by non-editing widgets: {dead}"


def test_editor_focus_releases_on_escape_return_clear_and_all_canvas_clicks(
    populated_window: MainWindow, qtbot
) -> None:
    """Typing in sidebar filters must never permanently trap arrow or single-key shortcuts."""
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    filt = populated_window.sidebar._source_filter
    video_surface = populated_window.video_grid.panes[0].surface
    imaging_view = populated_window.imaging_pane.frame_label
    plot_viewport = populated_window.plot_pane.graphics_layout.viewport()

    for target_name, canvas in (
        ("video", video_surface),
        ("imaging", imaging_view),
        ("plot", plot_viewport),
    ):
        filt.setFocus(Qt.FocusReason.MouseFocusReason)
        QTest.keyClicks(filt, "ch")
        app.processEvents()
        assert filt.hasFocus() and filt.isModified()
        qtbot.mouseClick(canvas, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert not filt.hasFocus(), f"clicking {target_name} must release sidebar filter focus"
        assert _fires(
            populated_window,
            app.focusWidget() or populated_window,
            Qt.Key.Key_Right,
            Qt.KeyboardModifier.NoModifier,
        )
        filt.clear()

    # Escape, Return, and clearing text each reset modified state and restore shortcut reach
    for gesture in ("escape", "return", "clear"):
        filt.setFocus(Qt.FocusReason.MouseFocusReason)
        QTest.keyClicks(filt, "ch")
        app.processEvents()
        assert filt.isModified()
        if gesture == "escape":
            QTest.keyClick(filt, Qt.Key.Key_Escape)
        elif gesture == "return":
            QTest.keyClick(filt, Qt.Key.Key_Return)
        else:
            filt.clear()
        app.processEvents()
        assert not filt.isModified(), f"{gesture} must clear QLineEdit.isModified()"
        if gesture in ("escape", "return"):
            assert not filt.hasFocus(), f"{gesture} must release filter focus"
        assert _fires(
            populated_window,
            app.focusWidget() or populated_window,
            Qt.Key.Key_Right,
            Qt.KeyboardModifier.NoModifier,
        )
        filt.clear()
