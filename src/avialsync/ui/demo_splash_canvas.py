"""Custom-painted Demo Mode badge and interactive annotated workspace canvas."""

from __future__ import annotations

import math
import weakref
from collections.abc import Sequence

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QAccessible,
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from avialsync.ui.accessible_views import register_painted
from avialsync.ui.demo_splash_layout import (
    DemoCanvasPlan,
    DemoRegion,
    PlacedCallout,
    plan_demo_canvas,
)
from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr
from avialsync.ui.theme import (
    accent_hue,
    demo_callout_ink,
    demo_splash_dim_color,
    demo_splash_halo_color,
    marker_color,
    on_surface,
    separator_color,
    surface_color,
    system_accent,
)

__all__ = ["DemoAnnotatedCanvas", "DemoModeBadge"]

_PICTURE_HALO = demo_splash_halo_color()
_SPOTLIGHT_DIM = demo_splash_dim_color()
_ARROW_KEYS = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
_PALETTE_EVENTS = (
    QEvent.Type.PaletteChange,
    QEvent.Type.ApplicationPaletteChange,
    QEvent.Type.FontChange,
    QEvent.Type.StyleChange,
)


class DemoModeBadge(QWidget):
    """Palette-live pill badge announcing that AvialSync is running in Demo Mode."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = tr("DEMO MODE")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr("Demo Mode active"))
        self.setToolTip(
            tr(
                "Running the built-in synthetic demo session — "
                "all videos, traces, and poses are generated locally."
            )
        )

    def _badge_font(self) -> QFont:
        font = QFont(self.font())
        font.setBold(True)
        if font.pointSizeF() > 0:
            font.setPointSizeF(max(8.0, font.pointSizeF() * 0.88))
        return font

    def sizeHint(self) -> QSize:  # noqa: N802
        metrics = QFontMetrics(self._badge_font())
        width = spacing("m", self) * 2 + 12 + metrics.horizontalAdvance(self._text)
        height = max(22, metrics.height() + spacing("xs", self) * 2 + 2)
        return QSize(width, height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in _PALETTE_EVENTS:
            self.updateGeometry()
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        palette = self.palette()
        hue = accent_hue(palette)
        accent = system_accent(palette)
        if accent.hslHueF() < 0.0:
            accent = on_surface(palette, hue, saturation=0.72)
        ink = on_surface(palette, hue, saturation=0.75)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = rect.height() * 0.5
        fill = QColor(accent)
        fill.setAlpha(38 if surface_color(palette).lightnessF() < 0.5 else 26)
        border = QColor(accent)
        border.setAlpha(195)
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.25))
        painter.drawRoundedRect(rect, radius, radius)

        pad_x = float(spacing("m", self))
        dot_center = QPointF(rect.left() + pad_x + 3.0, rect.center().y())
        glow = QColor(accent)
        glow.setAlpha(75)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(dot_center, 5.5, 5.5)
        painter.setBrush(ink)
        painter.drawEllipse(dot_center, 3.2, 3.2)

        painter.setFont(self._badge_font())
        painter.setPen(ink)
        text_rect = QRectF(
            dot_center.x() + 7.5,
            rect.top(),
            max(10.0, rect.right() - dot_center.x() - pad_x - 5.0),
            rect.height(),
        )
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._text,
        )
        painter.end()


class DemoAnnotatedCanvas(QWidget):
    """Interactive annotated screenshot marking each workspace region with an arrow."""

    def __init__(
        self,
        pixmap: QPixmap,
        regions: Sequence[DemoRegion],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._pixmap = pixmap
        self._regions = tuple(regions)
        self._active_index: int | None = None
        self._last_plan: DemoCanvasPlan | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(620, 340)
        self.setAccessibleName(tr("Annotated demo workspace screenshot"))
        self.setAccessibleDescription(
            tr(
                "Shows the live demo window with numbered boxes and arrows pointing to "
                "each workspace region. Hover or use Left and Right arrows to spotlight."
            )
        )
        self_ref = weakref.ref(self)
        register_painted(
            self,
            QAccessible.Role.Graphic,
            lambda: c._accessible_value() if (c := self_ref()) is not None else "",
            lambda: c._accessible_detail() if (c := self_ref()) is not None else "",
        )

    @property
    def regions(self) -> tuple[DemoRegion, ...]:
        """Workspace regions annotated on this canvas."""
        return self._regions

    @property
    def active_index(self) -> int | None:
        """Index (0-based) of the currently spotlighted callout, or ``None``."""
        return self._active_index

    @property
    def last_plan(self) -> DemoCanvasPlan | None:
        """Most recently computed :class:`DemoCanvasPlan`."""
        return self._last_plan

    def set_active_index(self, index: int | None) -> None:
        """Spotlight region *index* (0-based) or restore the full overview."""
        clamped = index if index is not None and 0 <= index < len(self._regions) else None
        if clamped != self._active_index:
            self._active_index = clamped
            self.update()

    def _accessible_value(self) -> str:
        if self._active_index is not None and 0 <= self._active_index < len(self._regions):
            region = self._regions[self._active_index]
            return f"{region.title}: {region.summary}"
        return tr("{count} workspace regions marked").format(count=len(self._regions))

    def _accessible_detail(self) -> str:
        return "; ".join(f"{idx}. {r.title}" for idx, r in enumerate(self._regions, start=1))

    def _pixmap_aspect(self) -> float:
        dpr = max(1.0, self._pixmap.devicePixelRatio())
        w, h = self._pixmap.width() / dpr, self._pixmap.height() / dpr
        return (w / h) if h > 0 else 1.6

    def _compute_plan(self) -> DemoCanvasPlan:
        line_h = QFontMetricsF(self._caption_font()).lineSpacing()
        plan = plan_demo_canvas(QRectF(self.rect()), self._pixmap_aspect(), self._regions, line_h)
        self._last_plan = plan
        return plan

    def _title_font(self) -> QFont:
        font = QFont(self.font())
        font.setBold(True)
        if font.pointSizeF() > 0:
            font.setPointSizeF(max(8.0, font.pointSizeF() * 0.92))
        return font

    def _caption_font(self) -> QFont:
        font = QFont(self.font())
        if font.pointSizeF() > 0:
            font.setPointSizeF(max(7.5, font.pointSizeF() * 0.84))
        return font

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in _PALETTE_EVENTS:
            self.update()

    def event(self, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.ShortcutOverride
            and isinstance(event, QKeyEvent)
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and event.key() in _ARROW_KEYS
        ):
            event.accept()
            return True
        return super().event(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.set_active_index(None)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        super().mouseMoveEvent(event)
        plan = self._last_plan or self._compute_plan()
        pos = event.position()
        hit = next(
            (idx for idx, item in enumerate(plan.callouts) if item.card_rect.contains(pos)),
            None,
        )
        if hit is None:
            hits = [
                (item.box_rect.width() * item.box_rect.height(), idx)
                for idx, item in enumerate(plan.callouts)
                if item.box_rect.contains(pos)
            ]
            hit = min(hits)[1] if hits else None
        self.set_active_index(hit)

    def step_active(self, delta: int) -> None:
        """Advance or rewind the spotlighted callout by *delta* steps."""
        if not (count := len(self._regions)):
            return
        nxt = (
            (0 if delta >= 0 else count - 1)
            if self._active_index is None
            else (self._active_index + delta) % count
        )
        self.set_active_index(nxt)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self.step_active(1)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self.step_active(-1)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        plan = self._compute_plan()
        palette = self.palette()
        self._paint_screenshot(painter, plan, palette)
        order = [idx for idx in range(len(plan.callouts)) if idx != self._active_index]
        if self._active_index is not None and 0 <= self._active_index < len(plan.callouts):
            order.append(self._active_index)
        for idx in order:
            item = plan.callouts[idx]
            color = marker_color(palette, idx)
            dimmed = self._active_index is not None and idx != self._active_index
            focused = self._active_index == idx
            self._paint_region_box(painter, item, color, dimmed=dimmed, focused=focused)
            self._paint_arrow(painter, item, color, dimmed=dimmed, focused=focused)
            self._paint_card(painter, item, palette, color, dimmed=dimmed, focused=focused)
        painter.end()

    def _paint_screenshot(self, painter: QPainter, plan: DemoCanvasPlan, palette: QPalette) -> None:
        img_rect = plan.image_rect
        frame_path = QPainterPath()
        frame_path.addRoundedRect(img_rect, 8.0, 8.0)
        painter.save()
        painter.setClipPath(frame_path)
        if not self._pixmap.isNull():
            painter.drawPixmap(img_rect.toRect(), self._pixmap)
        if self._active_index is not None and 0 <= self._active_index < len(plan.callouts):
            spotlight = QPainterPath()
            spotlight.addRoundedRect(plan.callouts[self._active_index].box_rect, 5.0, 5.0)
            painter.fillPath(frame_path.subtracted(spotlight), _SPOTLIGHT_DIM)
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(separator_color(palette, active=True), 1.25))
        painter.drawRoundedRect(img_rect, 8.0, 8.0)

    def _paint_region_box(
        self,
        painter: QPainter,
        item: PlacedCallout,
        color: QColor,
        *,
        dimmed: bool,
        focused: bool,
    ) -> None:
        box = item.box_rect
        alpha_scale = 0.45 if dimmed else 1.0
        halo = QColor(_PICTURE_HALO)
        halo.setAlpha(round(halo.alpha() * alpha_scale))
        stroke = QColor(color)
        stroke.setAlpha(round(255 * alpha_scale))
        wash = QColor(color)
        wash.setAlpha(34 if focused else (10 if dimmed else 20))
        width = 2.6 if focused else 1.85
        painter.setBrush(wash)
        painter.setPen(QPen(halo, width + 1.8))
        painter.drawRoundedRect(box, 4.5, 4.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(stroke, width))
        painter.drawRoundedRect(box, 4.5, 4.5)
        _paint_number_badge(painter, item.badge_rect, item.index, stroke, dimmed=dimmed)

    def _paint_arrow(
        self,
        painter: QPainter,
        item: PlacedCallout,
        color: QColor,
        *,
        dimmed: bool,
        focused: bool,
    ) -> None:
        alpha_scale = 0.42 if dimmed else 1.0
        stroke = QColor(color)
        stroke.setAlpha(round(255 * alpha_scale))
        halo = QColor(_PICTURE_HALO)
        halo.setAlpha(round(165 * alpha_scale))
        dx = item.arrow_end.x() - item.arrow_ctrl2.x()
        dy = item.arrow_end.y() - item.arrow_ctrl2.y()
        norm = math.hypot(dx, dy) or 1.0
        ux, uy = dx / norm, dy / norm
        head_len = 9.5 if focused else 8.2
        head_half = 4.6 if focused else 3.9
        shaft_end = QPointF(
            item.arrow_end.x() - ux * (head_len * 0.78),
            item.arrow_end.y() - uy * (head_len * 0.78),
        )
        path = QPainterPath(item.arrow_start)
        path.cubicTo(item.arrow_ctrl1, item.arrow_ctrl2, shaft_end)
        pen_w = 2.35 if focused else 1.65
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(halo, pen_w + 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(path)
        painter.setPen(QPen(stroke, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(path)

        base_x = item.arrow_end.x() - ux * head_len
        base_y = item.arrow_end.y() - uy * head_len
        px, py = -uy * head_half, ux * head_half
        head = QPolygonF(
            [
                item.arrow_end,
                QPointF(base_x + px, base_y + py),
                QPointF(base_x - px, base_y - py),
            ]
        )
        painter.setPen(QPen(halo, 1.1))
        painter.setBrush(stroke)
        painter.drawPolygon(head)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(item.arrow_start, 2.5, 2.5)

    def _paint_card(
        self,
        painter: QPainter,
        item: PlacedCallout,
        palette: QPalette,
        color: QColor,
        *,
        dimmed: bool,
        focused: bool,
    ) -> None:
        card = item.card_rect
        bg = QColor(
            palette.color(QPalette.ColorRole.Base)
            if surface_color(palette).lightnessF() >= 0.5
            else surface_color(palette)
        )
        if dimmed:
            bg.setAlpha(155)
        border = QColor(color if focused else separator_color(palette, active=True))
        if dimmed:
            border.setAlpha(110)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.9 if focused else 1.0))
        painter.drawRoundedRect(card, 7.0, 7.0)

        bar_color = QColor(color)
        bar_color.setAlpha(120 if dimmed else 235)
        accent_strip = QRectF(card.left() + 3.0, card.top() + 6.0, 3.0, card.height() - 12.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bar_color)
        painter.drawRoundedRect(accent_strip, 1.5, 1.5)

        badge_s = 16.0
        card_badge = QRectF(card.left() + 10.0, card.top() + 6.0, badge_s, badge_s)
        _paint_number_badge(painter, card_badge, item.index, bar_color, dimmed=dimmed)
        self._paint_card_text(painter, item, palette, card, card_badge, dimmed=dimmed)

    def _paint_card_text(
        self,
        painter: QPainter,
        item: PlacedCallout,
        palette: QPalette,
        card: QRectF,
        card_badge: QRectF,
        *,
        dimmed: bool,
    ) -> None:
        title_font = self._title_font()
        painter.setFont(title_font)
        ink = QColor(palette.color(QPalette.ColorRole.WindowText))
        ink.setAlpha(135 if dimmed else 255)
        painter.setPen(ink)
        title_rect = QRectF(
            card_badge.right() + 5.0,
            card.top() + 4.0,
            max(20.0, card.right() - card_badge.right() - 10.0),
            card_badge.height() + 4.0,
        )
        elided = QFontMetricsF(title_font).elidedText(
            item.region.title, Qt.TextElideMode.ElideRight, title_rect.width()
        )
        align_title = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        painter.drawText(title_rect, align_title, elided)

        painter.setFont(self._caption_font())
        ink.setAlpha(105 if dimmed else 198)
        painter.setPen(ink)
        body_rect = QRectF(
            card.left() + 10.0,
            title_rect.bottom() + 1.0,
            max(20.0, card.width() - 16.0),
            max(12.0, card.bottom() - title_rect.bottom() - 4.0),
        )
        align_body = int(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
        )
        painter.drawText(body_rect, align_body, item.region.summary)


def _paint_number_badge(
    painter: QPainter, rect: QRectF, number: int, fill: QColor, *, dimmed: bool
) -> None:
    """Paint a crisp circular index badge with dark separation halo."""
    painter.save()
    halo = QColor(_PICTURE_HALO)
    halo.setAlpha(110 if dimmed else 210)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(halo)
    painter.drawEllipse(rect.adjusted(-1.2, -1.2, 1.2, 1.2))
    painter.setBrush(fill)
    painter.drawEllipse(rect)
    ink = demo_callout_ink(fill)
    ink.setAlpha(160 if dimmed else 255)
    font = QFont(painter.font())
    font.setBold(True)
    font.setPixelSize(max(9, round(rect.height() * 0.62)))
    painter.setFont(font)
    painter.setPen(ink)
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), str(number))
    painter.restore()
