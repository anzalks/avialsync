"""Tests for Export Annotation Grid and annotated frame PNG export."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from avialsync.core.timeline import TimeMap
from avialsync.engine.stimulus_grid_layout import GridVideo
from avialsync.ui import stimulus_grid_sources as sources
from avialsync.ui.annotation_grid_export import AnnotatedFramesExportWorker
from avialsync.ui.main_window import MainWindow


def _write_tiny_video(path: Path, frames: int = 12, fps: int = 10) -> None:
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        tb = Fraction(1, fps)
        stream.time_base = tb
        stream.codec_context.time_base = tb
        for idx in range(frames):
            rgb = np.full((48, 64, 3), min(255, 30 + idx * 18), dtype=np.uint8)
            vf = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            vf.pts = idx
            vf.time_base = tb
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    finally:
        container.close()


def test_annotation_grid_action_is_bound_in_edits_and_exports_and_preselects_annotations(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """Export Annotation Grid enables when media + annotations exist and preselects flags."""
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qapp.processEvents()
    try:
        edits_btn = window.changes_panel._annotation_grid_button
        exports_btn = window.export_panel.button("annotation-grid")
        assert edits_btn.action is exports_btn.action
        assert edits_btn.action is not None
        assert not edits_btn.isEnabled()

        vid_path = tmp_path / "cam0.mp4"
        _write_tiny_video(vid_path)
        window.video_grid._paths.append(str(vid_path))
        window.annotation_store.add_range(0.2, 0.8, "Grooming")
        window.annotation_store.add_point(1.0, "Rear")
        window._refresh_action_availability()
        qapp.processEvents()

        assert edits_btn.isEnabled()
        assert exports_btn.isEnabled()

        dialog, _rows = sources.build_stimulus_dialog(window)
        qtbot.addWidget(dialog)
        assert dialog.select_annotation_source() is True
        assert "Annotations / Flags" in dialog.channel_combo.currentText()
        assert dialog.selected_events() == pytest.approx((0.2, 1.0))
        assert dialog.after_spin.value() == pytest.approx(0.6)
        combo_labels = [
            dialog.channel_combo.itemText(i) for i in range(dialog.channel_combo.count())
        ]
        assert any("Annotation — Grooming" in lbl for lbl in combo_labels)
        assert any("Annotation — Rear" in lbl for lbl in combo_labels)
    finally:
        if isValid(window):
            window.close()


def test_annotated_frames_export_worker_writes_png_images(
    qapp: QApplication, qtbot, tmp_path: Path
) -> None:
    """AnnotatedFramesExportWorker writes one aligned PNG per selected timestamp."""
    vid_path = tmp_path / "cam_frames.mp4"
    _write_tiny_video(vid_path)
    out_dir = tmp_path / "exported_frames"
    grid_vid = GridVideo(vid_path, "cam_frames.mp4", TimeMap())
    worker = AnnotatedFramesExportWorker(
        (grid_vid,),
        (0.2, 0.6),
        out_dir,
        sources.grid_labels(annotation=True),
    )
    done: list[tuple[int, str]] = []
    errors: list[str] = []
    worker.finished.connect(lambda count, folder: done.append((count, folder)))
    worker.error.connect(errors.append)
    worker.run()

    assert errors == []
    assert len(done) == 1
    assert done[0][0] == 2
    pngs = sorted(out_dir.glob("annotation_*.png"))
    assert len(pngs) == 2
    assert all(p.stat().st_size > 100 for p in pngs)
