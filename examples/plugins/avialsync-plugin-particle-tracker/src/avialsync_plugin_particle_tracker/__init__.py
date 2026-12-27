"""Minimal third-party AvialSync Plugin API v2 VideoAnalyzerPlugin example."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import numpy as np

from avialsync.core import sidecar_names
from avialsync.core.analyzer_api import (
    AnalyzerContext,
    AnalyzerResult,
    GeneratedTrackArtifact,
    OverlayEllipse,
    OverlayLayerSpec,
    PluginFrameOverlay,
    VideoAnalyzerPlugin,
)
from avialsync.core.classical_csv_writer import write_dlc_2d_csv
from avialsync.core.rois import combined_arena_mask
from avialsync.core.settings_schema import Setting
from avialsync.engine.pyav_reader import PyAVReader


class ExampleCentroidTrackerPlugin(VideoAnalyzerPlugin):
    """Minimal intensity-centroid tracker template for third-party analyzer plugins."""

    _configured: ClassVar[dict[str, Any]] = {}

    @classmethod
    def display_name(cls) -> str:
        return "Example Centroid Tracker"

    @classmethod
    def plugin_id(cls) -> str:
        return "example_particle"

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        return (Setting("quantile", "Foreground quantile", cls.display_name(), 0.98, float),)

    @classmethod
    def configure(cls, values: dict[str, Any]) -> None:
        cls._configured = dict(values)

    @classmethod
    def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]:
        return (OverlayLayerSpec("plugin.example_particle.centroid", "Example centroids"),)

    def analyze(
        self,
        context: AnalyzerContext,
        progress: Callable[[int, str], None],
        is_cancelled: Callable[[], bool],
    ) -> AnalyzerResult:
        raw_q = context.settings.get("quantile", self._configured.get("quantile", 0.98))
        q = float(raw_q) if isinstance(raw_q, int | float | str) else 0.98
        artifacts: list[GeneratedTrackArtifact] = []
        overlays: dict[str, dict[int, PluginFrameOverlay]] = {}
        for cam in context.cameras:
            with PyAVReader(cam.media_path) as reader:
                coords = np.full((reader.frame_count, 3), np.nan, dtype=np.float64)
                cam_ov: dict[int, PluginFrameOverlay] = {}
                for idx, _src_t, luma in reader.iter_frames(native_greyscale=True):
                    if is_cancelled():
                        return AnalyzerResult(summary="Cancelled.")
                    plane = luma.astype(np.float32)
                    if cam.rois:
                        plane = plane * combined_arena_mask(cam.rois, plane.shape).astype(
                            np.float32
                        )
                    ys, xs = np.nonzero(plane >= float(np.quantile(plane, np.clip(q, 0.5, 0.999))))
                    if ys.size:
                        cx, cy = float(np.mean(xs)), float(np.mean(ys))
                        coords[idx] = (cx, cy, 1.0)
                        cam_ov[idx] = PluginFrameOverlay((OverlayEllipse(cx, cy, 8.0, 8.0, 0.0),))
            out_csv = (
                context.output_dir / f"{sidecar_names.flat_name(cam.media_path)}_example2d.csv"
                if context.output_dir is not None
                else sidecar_names.beside(cam.media_path, "_example2d.csv")
            )
            write_dlc_2d_csv(out_csv, "example_particle", len(coords), {"centroid": coords})
            artifacts.append(GeneratedTrackArtifact(out_csv, "pose2d", cam.camera_id, "overlay2d"))
            overlays[cam.camera_id] = cam_ov
            progress(100, f"Tracked {cam.label}")
        return AnalyzerResult(
            artifacts=tuple(artifacts),
            overlays={"plugin.example_particle.centroid": overlays} if overlays else {},
            summary=f"Tracked {len(artifacts)} camera(s).",
        )
