"""Bidirectional spatial-to-temporal linking between 2P ROI imaging tiles and plot rows."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from avialsync.core.channel_reader import ChannelKey
from avialsync.core.commands import SetChannelVisibleCommand
from avialsync.ui.i18n import tr
from avialsync.ui.plot_modes import PLOT_MODE_STACKED

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "extract_roi_token",
    "install_roi_linking",
]

_ROI_RE = re.compile(r"(?:^|[._\s-])roi[_-]?(\d+)$", re.IGNORECASE)


@lru_cache(maxsize=4096)
def extract_roi_token(channel_name: str) -> str | None:
    """Normalize a channel name like ``'DfOverF.roi17'`` or ``'roi_17'`` to ``'roi17'``."""
    match = _ROI_RE.search(channel_name.strip())
    if match is None:
        return None
    return f"roi{int(match.group(1))}"


def install_roi_linking(window: MainWindow) -> None:
    """Connect ImagingPane ROI clicks and PlotPane row hovers bidirectionally."""
    window.imaging_pane.roi_clicked.connect(lambda roi_id: _on_roi_clicked(window, roi_id))
    window.plot_pane.hovered_channel_changed.connect(
        lambda key: _on_plot_channel_hovered(window, key)
    )


def _same_plane_parent(imaging_path: str | None, trace_source_id: str) -> bool:
    if not imaging_path or not trace_source_id:
        return False
    return Path(imaging_path).parent == Path(trace_source_id).parent


def _on_roi_clicked(window: MainWindow, roi_id: str) -> None:
    target_token = extract_roi_token(roi_id) or roi_id.lower()
    matched = [
        ch
        for ch in window.plot_pane.channels
        if (extract_roi_token(ch.name) or ch.name.lower()) == target_token
    ]
    if not matched:
        return
    active_img = window.imaging_pane.current_source_path()
    same_plane = [ch for ch in matched if _same_plane_parent(active_img, ch.reader.source_id)]
    row = same_plane[0] if same_plane else matched[0]
    if not row.visible:
        src_id = row.reader.source_id
        if hasattr(window, "document") and hasattr(window, "_mutations"):
            window.document.execute(
                SetChannelVisibleCommand(source_id=src_id, channel=row.name, visible=True),
                window._mutations,
            )
        else:
            window.sidebar.set_channel_visible(row.name, True, src_id)
            window.plot_pane.set_channel_visible(row.reader.key, True)
    if window.plot_pane.view_mode == PLOT_MODE_STACKED:
        window.plot_pane.scroll_to_channel(row.reader.key)
    else:
        window.plot_pane._refresh_mode_view()
    window.statusBar().showMessage(
        tr("Selected {roi} → plot trace {channel}").format(roi=roi_id, channel=row.name),
        2500,
    )


def _on_plot_channel_hovered(window: MainWindow, key: object) -> None:
    if not isinstance(key, ChannelKey):
        window.imaging_pane.highlight_roi(None)
        return
    token = extract_roi_token(key.channel_id)
    active_img = window.imaging_pane.current_source_path()
    all_imgs = window.imaging_pane.source_paths()
    if (
        token is not None
        and len(all_imgs) > 1
        and active_img is not None
        and not _same_plane_parent(active_img, key.source_id)
        and any(_same_plane_parent(img_p, key.source_id) for img_p in all_imgs)
    ):
        window.imaging_pane.highlight_roi(None)
        return
    window.imaging_pane.highlight_roi(token)
