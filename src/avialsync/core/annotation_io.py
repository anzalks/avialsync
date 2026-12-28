"""Headless CSV serialization and provenance publication for timeline annotations."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path

from avialsync.core.artifact_io import publish
from avialsync.core.artifact_provenance import record, write_companion

__all__ = ["MARKER_COLUMNS", "write_marker_rows"]

#: Columns of the annotation export. One authority shared by AnnotationStore and
#: ChangesExportWorker so the CSV layout cannot drift between them.
MARKER_COLUMNS: tuple[str, ...] = (
    "label",
    "comment",
    "t_master",
    "video_path",
    "frame_index",
    "media_timestamp",
    "t_end",
    "duration_s",
)


def write_marker_rows(
    path: Path,
    rows: Sequence[Sequence[object]],
    *,
    sources: tuple[Path, ...] = (),
    session: Path | None = None,
) -> None:
    """Write annotation *rows* to *path* with the standard header and companion."""

    def write(temporary: Path) -> None:
        with open(temporary, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(list(MARKER_COLUMNS))
            writer.writerows(rows)

    publish(path, write, kind="annotations", sources=sources)
    write_companion(
        path,
        record("annotations", sources, session=session, edit_counts={"annotations": len(rows)}),
        sources=sources,
    )
