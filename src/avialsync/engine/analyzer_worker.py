"""Background Qt worker executing a headless :class:`VideoAnalyzerPlugin` off the UI thread."""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Signal, Slot

from avialsync.core.analyzer_api import AnalyzerContext, VideoAnalyzerPlugin

logger = logging.getLogger(__name__)

__all__ = ["VideoAnalyzerWorker"]


class VideoAnalyzerWorker(QObject):
    """Run one :class:`VideoAnalyzerPlugin` under ``MainWindow._run_job`` (Rule 11)."""

    progress = Signal(int, str)
    finished = Signal(object)
    error = Signal(object)
    cancelled = Signal()

    def __init__(
        self,
        plugin: VideoAnalyzerPlugin | type[VideoAnalyzerPlugin],
        context: AnalyzerContext,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._plugin: VideoAnalyzerPlugin = plugin() if isinstance(plugin, type) else plugin
        self._context = context
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Request cooperative cancellation of the running analysis."""
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        """Return whether cooperative cancellation has been requested."""
        return self._cancel_event.is_set()

    def _emit_progress(self, percent: int, message: str = "") -> None:
        clamped = max(0, min(100, int(percent)))
        self.progress.emit(clamped, str(message))

    @Slot()
    def run(self) -> None:
        """Execute ``plugin.analyze`` off the UI thread and emit one terminal signal."""
        if self._cancel_event.is_set():
            self.cancelled.emit()
            return
        try:
            result = self._plugin.analyze(
                self._context,
                self._emit_progress,
                self.is_cancelled,
            )
        except Exception as exc:  # noqa: BLE001 - plugin execution boundary
            if self._cancel_event.is_set():
                self.cancelled.emit()
                return
            logger.warning(
                "Video analyzer %s failed",
                type(self._plugin).__name__,
                exc_info=True,
            )
            self.error.emit(exc)
            return
        if self._cancel_event.is_set():
            self.cancelled.emit()
            return
        self.progress.emit(100, result.summary or "Done")
        self.finished.emit(result)
