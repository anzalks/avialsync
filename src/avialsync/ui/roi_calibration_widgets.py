"""Shared table and click-draft helpers for ``ROICalibrationDialog`` and ``ROITool`` (D-266)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QPushButton, QTableWidgetItem, QWidget

from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.roi_tool import ROITool

__all__ = [
    "DEFAULT_WORLD_ANCHORS",
    "ROICalibrationDraft",
    "announce_calib_prompt",
    "cancel_calib_draft",
    "handle_calib_click",
    "insert_anchor_row",
    "make_calib_button",
    "read_table_anchors",
    "start_calib_draft",
    "undo_calib_click",
]

DEFAULT_WORLD_ANCHORS = (
    (0.0, 0.0, 0.0),
    (100.0, 0.0, 0.0),
    (100.0, 100.0, 0.0),
    (0.0, 100.0, 0.0),
    (0.0, 0.0, 50.0),
    (100.0, 0.0, 50.0),
)


@dataclass
class ROICalibrationDraft:
    """In-progress ROI physical calibration landmark clicks on one camera view."""

    camera_id: str
    mode: str
    clicks: list[tuple[float, float]] = field(default_factory=list)


def make_calib_button(parent: QWidget, text: str, desc: str) -> QPushButton:
    """Create an accessible ``QPushButton`` with name and description."""
    button = QPushButton(text, parent)
    button.setAccessibleName(text)
    button.setAccessibleDescription(desc)
    return button


def insert_anchor_row(
    table: Any, label: str, px: float, py: float, wx: float, wy: float, wz: float
) -> None:
    """Append one formatted calibration anchor row to *table*."""
    row = table.rowCount()
    table.insertRow(row)
    for col, text in enumerate((label, f"{px:.2f}", f"{py:.2f}", f"{wx:g}", f"{wy:g}", f"{wz:g}")):
        table.setItem(row, col, QTableWidgetItem(text))


def read_table_anchors(table: Any) -> list[Any]:
    """Read :class:`CalibrationAnchor` instances from *table*."""
    from avialsync.core.roi_calibration import CalibrationAnchor

    out: list[Any] = []
    for row in range(table.rowCount()):
        cells = [
            (table.item(row, j).text().strip() if table.item(row, j) else "0") for j in range(6)
        ]
        out.append(
            CalibrationAnchor(
                f"a{row + 1}",
                cells[0] or f"A{row + 1}",
                (float(cells[1]), float(cells[2])),
                (float(cells[3]), float(cells[4]), float(cells[5])),
            )
        )
    return out


def start_calib_draft(tool: ROITool, camera_id: str, *, mode: str) -> None:
    """Start interactive landmark clicking for ``ROICalibrationDialog``."""
    tool.cancel_draft()
    tool.window._cancel_competing_placement("roi")  # type: ignore[arg-type]
    if tool.window.clock.state.playing:
        tool.window.transport.play_toggled.emit(False)
    tool.calib_draft = ROICalibrationDraft(camera_id=camera_id, mode=mode)
    tool.window.video_grid.set_marker_place_mode(True)
    announce_calib_prompt(tool)
    tool._repaint()


def announce_calib_prompt(tool: ROITool) -> None:
    if tool.calib_draft is None:
        return
    msg = tr("Click calibration landmark {step} on {camera} (Escape to cancel).").format(
        step=len(tool.calib_draft.clicks) + 1, camera=Path(tool.calib_draft.camera_id).name
    )
    tool.window.transport.set_status(msg, "info")
    if tool.calib_dialog is not None:
        tool.calib_dialog.proposal_label.setText(msg)
        tool.calib_dialog._sync_states()


def handle_calib_click(tool: ROITool, video_path: str, x: float, y: float) -> bool:
    """Consume one video click while ``tool.calib_draft`` is active."""
    assert tool.calib_draft is not None
    if video_path != tool.calib_draft.camera_id:
        tool.window.transport.set_status(
            tr("Click on {camera} for this calibration, or press Escape to cancel.").format(
                camera=Path(tool.calib_draft.camera_id).name
            ),
            "warning",
        )
        return True
    tool.calib_draft.clicks.append((float(x), float(y)))
    if tool.calib_dialog is not None:
        tool.calib_dialog.append_clicked_pixel(float(x), float(y))
    if tool.calib_draft.mode == "scale_2pt" and len(tool.calib_draft.clicks) >= 2:
        tool.calib_draft = None
        tool.window.video_grid.set_marker_place_mode(False)
        if tool.calib_dialog is not None:
            tool.calib_dialog._sync_states()
    else:
        announce_calib_prompt(tool)
    tool._repaint()
    return True


def undo_calib_click(tool: ROITool) -> None:
    if tool.calib_draft is not None and tool.calib_draft.clicks:
        tool.calib_draft.clicks.pop()
        if tool.calib_dialog is not None:
            tool.calib_dialog.pop_last_anchor_row()
        announce_calib_prompt(tool)
        tool._repaint()


def cancel_calib_draft(tool: ROITool) -> None:
    if tool.calib_draft is None:
        return
    tool.calib_draft = None
    tool.window.video_grid.set_marker_place_mode(False)
    if tool.calib_dialog is not None:
        tool.calib_dialog._sync_states()
    tool._repaint()
