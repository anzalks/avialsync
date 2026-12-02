"""Pixel-level tests for shared accent-coloured checkmarks across all themes."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPalette
from PySide6.QtWidgets import QApplication, QCheckBox, QMenu, QTableWidgetItem

from avialsync.ui import theme
from avialsync.ui.sidebar import SensorInfoWidget
from avialsync.ui.tables import ThemedTable


@pytest.fixture
def themed_app(qapp: QApplication) -> Iterator[QApplication]:
    entry = QPalette(qapp.palette())
    dark = qapp.property("avialsync_theme_dark")
    native = qapp.property("avialsync_theme_native")
    theme.install_accent_tick_style(qapp)
    try:
        yield qapp
    finally:
        qapp.setPalette(entry)
        qapp.setProperty("avialsync_theme_dark", dark)
        qapp.setProperty("avialsync_theme_native", native)


def _count_matching_pixels(
    img_checked: QImage,
    img_unchecked: QImage,
    target: QColor,
    *,
    max_x: int | None = None,
) -> int:
    w = min(img_checked.width(), img_unchecked.width())
    if max_x is not None:
        w = min(w, max_x)
    h = min(img_checked.height(), img_unchecked.height())
    tr_r, tr_g, tr_b = target.red(), target.green(), target.blue()
    matched = 0
    for y in range(h):
        for x in range(w):
            c1 = img_checked.pixelColor(x, y)
            c0 = img_unchecked.pixelColor(x, y)
            if (c1.red(), c1.green(), c1.blue()) == (c0.red(), c0.green(), c0.blue()):
                continue
            dist = abs(c1.red() - tr_r) + abs(c1.green() - tr_g) + abs(c1.blue() - tr_b)
            if dist < 120:
                matched += 1
    return matched


@pytest.mark.parametrize("pref", [theme.THEME_DARK, theme.THEME_LIGHT, theme.THEME_SYSTEM])
def test_menu_checkbox_tree_and_table_ticks_use_shared_accent_across_themes(
    themed_app: QApplication, qtbot, pref: str
) -> None:
    """Every check surface renders visible accent-coloured ticks in Dark, Light, and System."""
    theme._apply(themed_app, pref, persist=False)
    themed_app.processEvents()

    # 1. QCheckBox (checked vs unchecked + tristate)
    cb_on = QCheckBox("Overlay visible")
    cb_on.setChecked(True)
    cb_off = QCheckBox("Overlay visible")
    cb_off.setChecked(False)
    cb_tri = QCheckBox("Overlay visible")
    cb_tri.setTristate(True)
    cb_tri.setCheckState(Qt.CheckState.PartiallyChecked)
    for w in (cb_on, cb_off, cb_tri):
        qtbot.addWidget(w)
        w.resize(180, 28)
        w.show()
    themed_app.processEvents()

    box_accent = theme.accent_tick_color(cb_on.palette(), surface_role=QPalette.ColorRole.Base)
    assert (
        _count_matching_pixels(
            cb_on.grab().toImage(), cb_off.grab().toImage(), box_accent, max_x=32
        )
        >= 12
    )
    assert (
        _count_matching_pixels(
            cb_tri.grab().toImage(), cb_off.grab().toImage(), box_accent, max_x=32
        )
        >= 8
    )

    # 2. QMenu checkable option (checked vs unchecked)
    menu_on = QMenu()
    act_on = menu_on.addAction("Dark")
    act_on.setCheckable(True)
    act_on.setChecked(True)
    menu_off = QMenu()
    act_off = menu_off.addAction("Dark")
    act_off.setCheckable(True)
    act_off.setChecked(False)
    for m in (menu_on, menu_off):
        qtbot.addWidget(m)
        m.ensurePolished()
        m.adjustSize()
    menu_accent = theme.accent_tick_color(menu_on.palette(), surface_role=QPalette.ColorRole.Window)
    assert (
        _count_matching_pixels(
            menu_on.grab().toImage(), menu_off.grab().toImage(), menu_accent, max_x=36
        )
        >= 8
    )

    # 3. SensorInfoWidget.tree (previously broken by QStyleSheetStyle)
    card_on = SensorInfoWidget("/rig/board.csv", ["ch0"], channel_visibility={"ch0": True})
    card_off = SensorInfoWidget("/rig/board.csv", ["ch0"], channel_visibility={"ch0": False})
    for c in (card_on, card_off):
        qtbot.addWidget(c)
        c.resize(260, 240)
        c.show()
    themed_app.processEvents()
    assert card_on.tree.styleSheet() == ""
    tree_accent = theme.accent_tick_color(
        card_on.tree.palette(), surface_role=QPalette.ColorRole.Base
    )
    assert (
        _count_matching_pixels(
            card_on.tree.viewport().grab().toImage(),
            card_off.tree.viewport().grab().toImage(),
            tree_accent,
            max_x=48,
        )
        >= 10
    )

    # 4. ThemedTable checkable item
    tbl_on = ThemedTable(1, 1)
    it_on = QTableWidgetItem("Event 1")
    it_on.setFlags(it_on.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    it_on.setCheckState(Qt.CheckState.Checked)
    tbl_on.setItem(0, 0, it_on)

    tbl_off = ThemedTable(1, 1)
    it_off = QTableWidgetItem("Event 1")
    it_off.setFlags(it_off.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    it_off.setCheckState(Qt.CheckState.Unchecked)
    tbl_off.setItem(0, 0, it_off)

    for t in (tbl_on, tbl_off):
        qtbot.addWidget(t)
        t.resize(220, 80)
        t.show()
    themed_app.processEvents()
    tbl_accent = theme.accent_tick_color(tbl_on.palette(), surface_role=QPalette.ColorRole.Base)
    assert (
        _count_matching_pixels(
            tbl_on.viewport().grab().toImage(),
            tbl_off.viewport().grab().toImage(),
            tbl_accent,
            max_x=40,
        )
        >= 10
    )


@pytest.mark.parametrize("raw_accent", ["#002050", "#ffd60a", "#0a60ff"])
def test_accent_tick_color_stays_readable_on_extreme_accents(raw_accent: str) -> None:
    """Ticks preserve the OS accent hue while guaranteeing surface contrast."""
    accent = QColor(raw_accent)
    for dark in (True, False):
        pal = theme._palette_with_surfaces(dark, accent)
        tick = theme.accent_tick_color(pal, surface_role=QPalette.ColorRole.Base)
        base = pal.color(QPalette.ColorRole.Base)
        assert abs(tick.lightnessF() - base.lightnessF()) >= 0.25
        assert tick.hslHueF() == pytest.approx(accent.hslHueF(), abs=0.02)
