"""Collapsible source-properties panels for VideoInfoWidget and SensorInfoWidget.

VideoPropertiesPanel: extended video metadata (codec, resolution, fps, file size, …).
SensorPropertiesPanel: channel metadata, cache status, import provenance.

Both implement as_plain_text() for the Copy-as-text button.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.drift import describe_drift
from avialsync.core.inspection import SourceInspection
from avialsync.core.source import VideoMetadata
from avialsync.ui.design_tokens import spacing
from avialsync.ui.i18n import tr
from avialsync.ui.theme import follow_palette
from avialsync.ui.time_format import format_rate
from avialsync.ui.video_timing import bit_depth_of, human_file_size

if TYPE_CHECKING:
    pass


def _frame_count_text(metadata: VideoMetadata) -> str:
    """Describe what the camera stored, and what it exposed but did not.

    Dropped exposures are real missing data, and nothing else in the readout
    shows them: the timeline stays correct because every stored frame is placed
    where it was exposed, and they are far too short to register as gaps — a
    one-frame drop is two sample intervals against a ten-interval threshold.
    Losing a quarter of a recording should not be silent.
    """
    stored = metadata.frame_count
    if stored is None:
        return "—"
    if metadata.dropped_frames <= 0:
        return f"{stored} recorded"
    exposed = stored + metadata.dropped_frames
    share = 100.0 * metadata.dropped_frames / exposed
    return f"{stored} recorded · {metadata.dropped_frames} dropped of {exposed} ({share:.1f}%)"


def _row(label: str, value: str) -> tuple[str, str]:
    return label, value


class _PropertiesBase(QGroupBox):
    """Shared skeleton: collapsible section with a Copy button."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._collapsed = True

        outer = QVBoxLayout(self)
        outer.setContentsMargins(spacing("s"), spacing("s"), spacing("s"), spacing("s"))
        outer.setSpacing(spacing("xs"))

        hdr = QHBoxLayout()
        self._toggle_btn = QPushButton("▶ " + title)
        self._toggle_btn.setFlat(True)
        # Left alignment on a push button has no palette-safe equivalent — it
        # genuinely needs a stylesheet. But any stylesheet hands the widget to
        # Qt's stylesheet style, which stops resolving unmentioned properties
        # from the application palette and pins them to the style's defaults;
        # the text colour goes with it, and this header stayed dark through a
        # switch to a dark theme. So the sheet names the colour too, and
        # `follow_palette` re-runs it on every appearance change.
        follow_palette(
            self._toggle_btn,
            lambda palette: (
                f"text-align:left;color: {palette.color(QPalette.ColorRole.ButtonText).name()};"
            ),
        )
        # A section header must not set the panel's minimum width. Its own
        # sizeHint is the full title, which in a 180 px sidebar pushed every
        # panel wider than the viewport; with the horizontal scrollbar off
        # that surplus was not scrolled to, it was cut off.
        self._toggle_btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._toggle_btn.clicked.connect(self._toggle)
        hdr.addWidget(self._toggle_btn, stretch=1)

        self._copy_btn = QPushButton(tr("Copy"))
        self._copy_btn.setFixedWidth(44)
        self._copy_btn.setToolTip(tr("Copy properties as plain text"))
        self._copy_btn.clicked.connect(
            lambda: QApplication.clipboard().setText(self.as_plain_text())
        )
        hdr.addWidget(self._copy_btn)
        outer.addLayout(hdr)

        self._body = QWidget()
        self._form = QFormLayout(self._body)
        self._form.setContentsMargins(spacing("s"), spacing("xs"), spacing("s"), spacing("xs"))
        self._form.setSpacing(spacing("xs"))
        # Below the width where label and value both fit, put the value on
        # its own line rather than letting the pair force the panel wider.
        self._form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self._body.setVisible(False)
        outer.addWidget(self._body)

        self._rows: list[tuple[str, QLabel]] = []
        self._title = title

    def toggle_expanded(self) -> None:
        """Open or close the section, as its own header button does."""
        self._toggle()

    def _toggle(self) -> None:
        self._collapsed = not self._collapsed
        self._body.setVisible(not self._collapsed)
        arrow = "▼" if not self._collapsed else "▶"
        self._toggle_btn.setText(f"{arrow} {self._title}")

    def _add_row(self, label: str, value: str) -> QLabel:
        lbl = QLabel(label)
        # A palette role, so the de-emphasis survives a theme change instead of
        # freezing at one grey that only reads on a light background.
        lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        val = QLabel(value)
        val.setWordWrap(True)
        self._form.addRow(lbl, val)
        self._rows.append((label, val))
        return val

    def _update_row(self, label: str, value: str) -> None:
        for lbl, val in self._rows:
            if lbl == label:
                val.setText(value)
                return

    def as_plain_text(self) -> str:
        lines = [self._title, "=" * len(self._title)]
        for lbl, val in self._rows:
            lines.append(f"{lbl:<26}{val.text()}")
        return "\n".join(lines)


class VideoPropertiesPanel(_PropertiesBase):
    """Collapsible properties panel for one video source."""

    def __init__(self, loader: Any, parent: QWidget | None = None) -> None:
        super().__init__(tr("Video Properties"), parent)
        self._loader = loader
        self._pane: Any = None  # VideoPane ref for live decode state
        self._populate()

    def _populate(self) -> None:
        lo = self._loader
        metadata = lo.video_metadata() if hasattr(lo, "video_metadata") else None
        if not isinstance(metadata, VideoMetadata):
            metadata = VideoMetadata(
                container=getattr(lo, "_container", ""),
                codec=getattr(lo, "_codec", "unknown"),
                profile=getattr(lo, "_profile", ""),
                pixel_format=getattr(lo, "_pix_fmt", ""),
                width=getattr(lo, "_width", 0),
                height=getattr(lo, "_height", 0),
                nominal_fps=getattr(lo, "_fps", 0.0),
                frame_count=getattr(lo, "_frame_count", None),
                duration=getattr(lo, "_duration", 0.0),
                start_time=getattr(lo, "_start_time", None),
                file_size_bytes=getattr(lo, "_file_size", 0),
            )
        self._metadata = metadata
        self._add_row("Container", metadata.container or "—")
        self._add_row("Codec", metadata.codec or "—")
        self._add_row("Profile", metadata.profile or "—")
        self._add_row("Pixel format", metadata.pixel_format or "—")
        w = metadata.width
        h = metadata.height
        self._add_row("Resolution", f"{w}×{h}" if w and h else "—")
        depth = bit_depth_of(metadata.pixel_format)
        self._add_row("Bit depth", f"{depth}-bit" if depth is not None else "—")
        self._add_row("Timing", "VFR" if metadata.is_vfr else "CFR")
        timing_summary = getattr(lo, "timing_summary", lambda: "")()
        timing_src = getattr(lo, "timing_file", lambda: "")()
        self._add_row(
            "Frame timing",
            str(timing_summary)
            if timing_summary
            else (Path(str(timing_src)).name if timing_src else "Video container"),
        )
        self._add_row("Nominal CFR", f"{format_rate(metadata.nominal_fps)} fps")
        if metadata.is_vfr:
            measured = (
                f"{format_rate(metadata.measured_fps)} fps average "
                f"({format_rate(metadata.min_frame_rate)}–{format_rate(metadata.max_frame_rate)})"
            )
        else:
            measured = f"{format_rate(metadata.measured_fps)} fps"
        self._add_row("Timestamp rate", measured)
        self._add_row("Frames", _frame_count_text(metadata))
        self._add_row("Decoder fps", "—")
        self._add_row("Decode mode", "—")
        fc = metadata.frame_count
        self._add_row("Frame count", str(fc) if fc is not None else "—")
        self._add_row("Duration", f"{metadata.duration:.3f} s")
        st = metadata.start_time
        self._add_row("Metadata start", f"{st:.3f} s" if st is not None else "—")
        sz = metadata.file_size_bytes
        self._add_row("File size", human_file_size(int(sz)) if sz else "—")
        self._add_row("Clock drift", "—")

    def set_pane(self, pane: Any) -> None:
        self._pane = pane

    def refresh_live(self) -> None:
        """Read the pane's current decode state; call when the panel is expanded.

        The rate reported is the *displayed* frame's own interval, taken from
        the presentation timestamps, not a decoder's running estimate. It is
        therefore a property of the footage rather than of how busy the machine
        is, which is what someone reading a measurement tool wants to see.
        """
        pane = self._pane
        if pane is None or not getattr(pane, "has_media", False):
            return
        self._update_row("Decoder fps", format_rate(pane.displayed_frame_rate_now()))
        self._update_row("Decode mode", "software (PyAV)")
        # The decoded frame is the authority on depth; the pixel format only
        # names what the encoder was asked for.
        decoded = getattr(pane, "source_format", None)
        if decoded is not None:
            self._update_row("Bit depth", f"{decoded.bits}-bit ({decoded.pix_fmt})")

    def _toggle(self) -> None:
        super()._toggle()
        if not self._collapsed:
            self.refresh_live()

    def set_drift(self, drift_ms_per_hour: float) -> None:
        self._update_row("Clock drift", describe_drift(drift_ms_per_hour))

    def set_timing_source(self, timing_file: str) -> None:
        self._update_row(
            "Frame timing",
            Path(timing_file).name if timing_file else "Video container",
        )


class SensorPropertiesPanel(_PropertiesBase):
    """Collapsible properties panel for one data source."""

    def __init__(
        self,
        inspection: SourceInspection,
        channel_infos: list[Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(tr("Sensor Properties"), parent)
        self._inspection = inspection
        self._channel_infos = list(channel_infos or [])
        self._populate(self._channel_infos)

    def _populate(self, channel_infos: list[Any]) -> None:
        ins = self._inspection
        # This is provenance, not a path operation.  Preserve the serialized
        # spelling so a session created on another OS remains inspectable.
        self._add_row("Path", ins.path)
        self._add_row("Loader", ins.loader_id or "—")
        self._add_row("FPS binding", ins.fps_binding or "—")

        if channel_infos:
            shown = [
                c
                if isinstance(c, str)
                else f"{c.name}" + (f" ({c.unit})" if getattr(c, "unit", "") else "")
                for c in channel_infos[:40]
            ]
            ch_lines = "; ".join(shown)
            if len(channel_infos) > 40:
                more = tr("… (+{more} more)").format(more=len(channel_infos) - 40)
                ch_lines = f"{ch_lines}; {more}"
            self._add_row("Channels", ch_lines)
            rates = list(
                {getattr(c, "rate_hz", None) for c in channel_infos if getattr(c, "rate_hz", None)}
            )
            self._add_row(
                "Sample rate",
                f"{rates[0]:,.0f} Hz" if len(rates) == 1 else ("mixed" if rates else "—"),
            )
        else:
            self._add_row("Channels", "—")
            self._add_row("Sample rate", "—")

        rep = ins.import_report
        if rep:
            import datetime as _dt

            ts = _dt.datetime.fromtimestamp(rep.import_timestamp).strftime("%Y-%m-%d %H:%M:%S")
            self._add_row("Imported at", ts)
            self._add_row("Rows parsed", f"{rep.rows_parsed:,}")
            self._add_row("NaN values", f"{rep.nan_count:,}")
            self._add_row("Gaps", str(rep.gap_count))
        else:
            self._add_row("Imported at", "—")
            self._add_row("Rows parsed", "—")
            self._add_row("NaN values", "—")
            self._add_row("Gaps", "—")

        flags = ins.integrity_flags
        flag_text = "; ".join(flags.flag_labels()) if flags.any_flag else "none"
        self._add_row("Integrity", flag_text)

    def update_inspection(self, inspection: SourceInspection) -> None:
        self._inspection = inspection
        # Rebuild body completely
        while self._form.rowCount():
            self._form.removeRow(0)
        self._rows.clear()
        self._populate(self._channel_infos)
