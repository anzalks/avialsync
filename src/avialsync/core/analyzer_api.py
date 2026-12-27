"""Headless Plugin API v2 active video analyzer contracts and overlay specifications."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Final

import numpy as np
from numpy.typing import NDArray

from avialsync.core.rois import ROISpec
from avialsync.core.settings_schema import Setting

if TYPE_CHECKING:
    from avialsync.core.calibration import Calibration, CameraModel
    from avialsync.core.timeline import TimeMap

__all__ = [
    "PLUGIN_API_VERSION",
    "AnalyzerContext",
    "AnalyzerResult",
    "CameraAnalyzerInput",
    "GeneratedTrackArtifact",
    "OverlayEllipse",
    "OverlayLayerSpec",
    "OverlayPolyline",
    "OverlayVector",
    "PluginFrameOverlay",
    "PropMotionProposal",
    "VideoAnalyzerPlugin",
    "_Nameable",
    "default_display_name",
]

#: The plugin API this application implements (D-220, D-263).
PLUGIN_API_VERSION: Final[int] = 2

#: Break class names after a lowercase/digit run or before the last capital starting a word.
_NAME_WORD_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def default_display_name(cls: type) -> str:
    """Derive a readable format or capability name from a plugin class name."""
    name = cls.__name__
    for suffix in ("Loader", "Source", "Plugin"):
        if name.endswith(suffix) and name != suffix:
            name = name[: -len(suffix)]
    return _NAME_WORD_BOUNDARY.sub(" ", name) or cls.__name__


class _Nameable:
    """Naming and declarative-preference hooks shared by every plugin contract."""

    api_version: ClassVar[int] = PLUGIN_API_VERSION

    @classmethod
    def display_name(cls) -> str:
        """Return the human-readable name for this format or analyzer."""
        return default_display_name(cls)

    @classmethod
    def display_aliases(cls) -> list[str]:
        """Return extra labels this loader should also be offered under."""
        return []

    @classmethod
    def plugin_id(cls) -> str:
        """Stable identifier under which ``plugins/<plugin_id>/`` settings are stored."""
        return cls.__name__.lower()

    @classmethod
    def settings(cls) -> tuple[Setting, ...]:
        """Declarative preferences exposed for this plugin."""
        return ()

    @classmethod
    def configure(cls, values: dict[str, Any]) -> None:
        """Receive current values of :meth:`settings`, keyed by the plugin's own keys."""


@dataclass(frozen=True, slots=True)
class OverlayLayerSpec:
    """Declarative video-overlay layer specification contributed by a plugin (Rule 13)."""

    overlay_id: str
    label: str
    group: str = "Plugins"
    default_visible: bool = True
    per_camera: bool = True
    description: str = ""


@dataclass(frozen=True, slots=True)
class OverlayEllipse:
    """One body/detection ellipse drawn over a video frame, paired with glyph & dash style."""

    cx: float
    cy: float
    major: float
    minor: float
    angle_rad: float
    label: str = ""
    style: str = "solid"
    glyph: str = "circle"
    palette_index: int = 0


@dataclass(frozen=True, slots=True)
class OverlayPolyline:
    """One open or closed polyline (midline, skeleton, contour) over a video frame."""

    points: tuple[tuple[float, float], ...]
    closed: bool = False
    label: str = ""
    style: str = "solid"
    palette_index: int = 0


@dataclass(frozen=True, slots=True)
class OverlayVector:
    """One directed vector (heading, velocity, gaze ray) over a video frame."""

    x0: float
    y0: float
    x1: float
    y1: float
    label: str = ""
    palette_index: int = 0


@dataclass(frozen=True, slots=True)
class PluginFrameOverlay:
    """Headless geometric primitives drawn on one camera at one integer frame index."""

    ellipses: tuple[OverlayEllipse, ...] = ()
    polylines: tuple[OverlayPolyline, ...] = ()
    vectors: tuple[OverlayVector, ...] = ()


@dataclass(frozen=True, slots=True)
class CameraAnalyzerInput:
    """Frozen snapshot of one loaded camera handed to a background video analyzer."""

    camera_id: str
    label: str
    media_path: Path
    frame_times: NDArray[np.float64]
    time_map: TimeMap
    rois: tuple[ROISpec, ...] = ()
    camera_model: CameraModel | None = None


@dataclass(frozen=True, slots=True)
class AnalyzerContext:
    """Complete headless context passed to :meth:`VideoAnalyzerPlugin.analyze`."""

    cameras: tuple[CameraAnalyzerInput, ...]
    calibration: Calibration | None = None
    props: tuple[Any, ...] = ()
    ab_range: tuple[float, float] | None = None
    output_dir: Path | None = None
    settings: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class GeneratedTrackArtifact:
    """An artifact written by an analyzer for automatic session import."""

    path: Path
    kind: str
    camera_id: str | None = None
    role: str = "overlay2d"
    label: str = ""
    trigger_channels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PropMotionProposal:
    """Evidence-backed prop motion proposal requiring explicit user review (Rule 8)."""

    prop_name: str
    kind: str
    summary: str
    wheel_observations: tuple[Any, ...] = ()
    wheel_checks: tuple[Any, ...] = ()
    belt_visual_frames: tuple[Any, ...] = ()
    ball_visual_frames: tuple[Any, ...] = ()
    derived_csv_path: Path | None = None


@dataclass(frozen=True, slots=True)
class AnalyzerResult:
    """Structured output returned by :meth:`VideoAnalyzerPlugin.analyze`."""

    artifacts: tuple[GeneratedTrackArtifact, ...] = ()
    prop_proposals: tuple[PropMotionProposal, ...] = ()
    #: ``overlay_id -> camera_id -> frame_index -> PluginFrameOverlay``.
    overlays: dict[str, dict[str, dict[int, PluginFrameOverlay]]] = field(default_factory=dict)
    summary: str = ""
    warnings: tuple[str, ...] = ()


class VideoAnalyzerPlugin(_Nameable, ABC):
    """Plugin API v2 contract for active background video analysis and tracking."""

    api_version: ClassVar[int] = PLUGIN_API_VERSION

    @classmethod
    def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]:
        """Declare any custom video overlay layers this analyzer renders into."""
        return ()

    @abstractmethod
    def analyze(
        self,
        context: AnalyzerContext,
        progress: Callable[[int, str], None],
        is_cancelled: Callable[[], bool],
    ) -> AnalyzerResult:
        """Run headless analysis off the UI thread and return generated artifacts/proposals."""
