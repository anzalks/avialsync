"""Apply linked plot geometry once after every row has resized."""

from collections.abc import Callable

import pyqtgraph as pg
from PySide6.QtCore import QRectF
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QWidget
from shiboken6 import isValid


class PlotStackView(pg.GraphicsLayoutWidget):
    """Keep the existing ViewBox links coherent through a synchronous relayout.

    Qt resizes rows sequentially. A master's resize signal otherwise aligns
    children against their old geometry, publishing wrong intermediate ranges
    and then undoing that work when each child resizes. Defer only that link
    calculation until the complete layout has its new geometry.
    """

    def __init__(
        self, views: Callable[[], list[pg.ViewBox | None]], parent: QWidget | None = None
    ) -> None:
        self._views = views
        super().__init__(parent)
        scene = self.scene()
        if scene is not None:
            scene.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.NoIndex)

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        """Restore pre-existing link blocks even if the layout raises."""
        ci_before = getattr(self, "ci", None)
        prev_ci_width = ci_before.geometry().width() if ci_before is not None else -1.0
        states = [
            (view, view.linksBlocked)
            for view in self._views()
            if view is not None and isValid(view)
        ]
        for view, _blocked in states:
            view.blockLink(True)
        try:
            if (
                event is not None
                and event.oldSize().isValid()
                and event.oldSize().width() == event.size().width()
                and bool(getattr(self, "autoPixelRange", False))
                and self.transform().isIdentity()
            ):
                new_rect = QRectF(0.0, 0.0, float(self.size().width()), float(self.size().height()))
                self.range = new_rect
                self.setSceneRect(new_rect)
                central = getattr(self, "centralWidget", None)
                if central is not None:
                    central.setGeometry(new_rect)
                QGraphicsView.resizeEvent(self, event)
            else:
                super().resizeEvent(event)
        finally:
            for view, blocked in states:
                view.blockLink(blocked)
        ci_after = getattr(self, "ci", None)
        curr_ci_width = ci_after.geometry().width() if ci_after is not None else 0.0
        width_changed = (
            round(prev_ci_width) != round(curr_ci_width)
            if event is None
            else (not event.oldSize().isValid() or event.oldSize().width() != event.size().width())
        )
        try:
            for view, blocked in states:
                if not blocked:
                    x_master = view.linkedView(0)
                    if x_master is not None:
                        if width_changed or view.viewRange()[0] != x_master.viewRange()[0]:
                            view.linkedXChanged()
                    if view.linkedView(1) is not None:
                        view.linkedYChanged()
        finally:
            # pyqtgraph's link calculation unconditionally releases its
            # target's block. Preserve blocks owned by another caller too.
            for view, blocked in states:
                view.blockLink(blocked)
