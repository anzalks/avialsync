"""Shared accent-coloured checkmarks across menus, checkboxes, trees, and tables.

Qt's platform styles draw check indicators inconsistently under explicit Dark/Light
palettes and Windows 11 native theming: ``QWindows11Style`` paints ``QCheckBox`` and
item-view ticks in ``QPalette.Window`` (black in Dark, white in Light) and paints
``QMenu`` ticks directly inside ``CE_MenuItem`` in faint grey. A ``QProxyStyle`` that
overrides only indicator drawing unifies every tick on :func:`accent_tick_color`
(derived from :func:`~avialsync.ui.theme.system_accent`, matching the seek bar)
without altering a single control metric or installing a stylesheet.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QProxyStyle,
    QStyle,
    QStyleFactory,
    QStyleOption,
    QStyleOptionMenuItem,
    QWidget,
)

from avialsync.ui import theme

__all__ = ["accent_tick_color", "install_accent_tick_style"]

_MIN_ACCENT_CONTRAST = 0.25
_RESCUE_CONTRAST = 0.36
_installed_styles: dict[int, _AccentTickStyle] = {}


def accent_tick_color(
    palette: QPalette,
    *,
    surface_role: QPalette.ColorRole = QPalette.ColorRole.Base,
) -> QColor:
    """Return the seek-bar accent colour, holding lightness readable on *surface_role*."""
    accent = QColor(theme.system_accent(palette))
    surface_l = palette.color(surface_role).lightnessF()
    accent_l = accent.lightnessF()
    if abs(accent_l - surface_l) >= _MIN_ACCENT_CONTRAST:
        return accent
    hue = max(0.0, accent.hslHueF())
    sat = accent.hslSaturationF()
    if surface_l < 0.5:
        target_l = min(0.88, max(accent_l, surface_l + _RESCUE_CONTRAST))
    else:
        target_l = max(0.16, min(accent_l, surface_l - _RESCUE_CONTRAST))
    return QColor.fromHslF(hue, sat, target_l)


def _square_inside(rect: QRect, inset: float = 1.0, max_side: float = 16.0) -> QRectF:
    box = QRectF(rect).adjusted(inset, inset, -inset, -inset)
    side = max(8.0, min(max_side, box.width(), box.height()))
    cx, cy = box.center().x(), box.center().y()
    return QRectF(cx - side / 2.0, cy - side / 2.0, side, side)


def _draw_tick_glyph(
    painter: QPainter,
    square: QRectF,
    color: QColor,
    *,
    tristate: bool = False,
    halo_color: QColor | None = None,
) -> None:
    """Paint the shared crisp vector tick (or tristate dash) inside *square*."""
    w, h = square.width(), square.height()
    x, y = square.left(), square.top()
    path = QPainterPath()
    if tristate:
        cy = y + h * 0.5
        path.moveTo(QPointF(x + w * 0.22, cy))
        path.lineTo(QPointF(x + w * 0.78, cy))
    else:
        path.moveTo(QPointF(x + w * 0.19, y + h * 0.53))
        path.lineTo(QPointF(x + w * 0.42, y + h * 0.76))
        path.lineTo(QPointF(x + w * 0.82, y + h * 0.26))

    stroke = max(1.9, min(2.6, w * 0.165))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if halo_color is not None:
        halo = QColor(halo_color)
        halo.setAlpha(215)
        halo_pen = QPen(
            halo,
            stroke + 1.8,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(halo_pen)
        painter.drawPath(path)
    pen = QPen(
        color,
        stroke,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    painter.setPen(pen)
    painter.drawPath(path)
    painter.restore()


class _AccentTickStyle(QProxyStyle):
    """Metric-neutral proxy style unifying check indicators on the accent colour."""

    def drawPrimitive(  # noqa: N802
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        if element in (
            QStyle.PrimitiveElement.PE_IndicatorCheckBox,
            QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck,
        ):
            self._draw_box_indicator(option, painter, widget)
            return
        if element == QStyle.PrimitiveElement.PE_IndicatorMenuCheckMark:
            palette = widget.palette() if widget is not None else option.palette
            enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
            tick = accent_tick_color(palette, surface_role=QPalette.ColorRole.Window)
            if not enabled:
                tick.setAlpha(115)
            halo = palette.color(QPalette.ColorRole.Window)
            _draw_tick_glyph(
                painter,
                _square_inside(option.rect, inset=0.5, max_side=14.0),
                tick,
                halo_color=halo,
            )
            return
        super().drawPrimitive(element, option, painter, widget)

    def drawControl(  # noqa: N802
        self,
        element: QStyle.ControlElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        if (
            element == QStyle.ControlElement.CE_MenuItem
            and isinstance(option, QStyleOptionMenuItem)
            and option.menuItemType == QStyleOptionMenuItem.MenuItemType.Normal
            and option.checkType != QStyleOptionMenuItem.CheckType.NotCheckable
            and option.checked
        ):
            unchecked = QStyleOptionMenuItem(option)
            unchecked.checked = False
            super().drawControl(element, unchecked, painter, widget)
            self._draw_menu_tick(option, painter, widget)
            return
        super().drawControl(element, option, painter, widget)

    def _draw_box_indicator(
        self,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None,
    ) -> None:
        palette = widget.palette() if widget is not None else option.palette
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        no_change = bool(state & QStyle.StateFlag.State_NoChange)
        mouseover = bool(state & QStyle.StateFlag.State_MouseOver)
        sunken = bool(state & QStyle.StateFlag.State_Sunken)

        square = _square_inside(option.rect, inset=1.0, max_side=16.0)
        fill = QColor(
            palette.color(QPalette.ColorRole.AlternateBase if sunken else QPalette.ColorRole.Base)
        )
        if not enabled:
            fill.setAlpha(165)

        if checked or no_change:
            tick = accent_tick_color(palette, surface_role=QPalette.ColorRole.Base)
            if not enabled:
                tick.setAlpha(115)
            border = QColor(tick)
        else:
            tick = None
            border = theme.neutral_on_canvas(palette, 0.55 if (mouseover and enabled) else 0.40)
            if not enabled:
                border.setAlpha(105)

        radius = max(2.2, square.width() * 0.18)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.35))
        painter.drawRoundedRect(square, radius, radius)
        painter.restore()

        if tick is not None:
            _draw_tick_glyph(painter, square, tick, tristate=no_change)

    def _draw_menu_tick(
        self,
        option: QStyleOptionMenuItem,
        painter: QPainter,
        widget: QWidget | None,
    ) -> None:
        palette = widget.palette() if widget is not None else option.palette
        enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        tick = accent_tick_color(palette, surface_role=QPalette.ColorRole.Window)
        if not enabled:
            tick.setAlpha(115)
        r = option.rect
        side = min(14, max(10, r.height() - 8))
        gutter_w = max(option.maxIconWidth, 24)
        left_pad = max(4, (gutter_w - side) // 2)
        logical = QRect(
            r.left() + left_pad,
            r.top() + (r.height() - side) // 2,
            side,
            side,
        )
        visual = QStyle.visualRect(option.direction, r, logical)
        halo = palette.color(QPalette.ColorRole.Window)
        _draw_tick_glyph(painter, QRectF(visual), tick, halo_color=halo)


def install_accent_tick_style(app: QApplication) -> None:
    """Install the shared accent-tick proxy style on *app* once, preserving metrics."""
    current = app.style()
    if isinstance(current, _AccentTickStyle):
        return
    base_name = current.name() if current is not None else ""
    base = QStyleFactory.create(base_name) if base_name else None
    proxy = _AccentTickStyle(base)
    _installed_styles[id(app)] = proxy
    app.setStyle(proxy)
