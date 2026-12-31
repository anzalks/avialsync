"""How two-photon planes become screen pixels: levels, averaging, overlay.

Everything here runs on an imaging reader thread, never on the UI thread, for
the same reason as for video: a window applied after an 8-bit reduction
stretches data that was already discarded. The raw plane is windowed here, in
its own units, before anything is reduced to a byte.

**Brightness and contrast are a view of one window, not a second one.** Each
channel stores the reference window measured from its data (``auto_low`` and
``auto_high``) and two dimensionless controls. Contrast narrows or widens the
window around its centre by powers of two; brightness moves the centre by a
fraction of the reference width. The stored numbers reproduce the same picture
when a session is reopened at a different frame, which a window measured from
"whatever frame showed first" would not.

**The moving average is centred and has an odd length**, so the averaged image
shown at frame *i* is centred on frame *i*. A trailing average would shift every
transient by half the window, which on a synchronisation tool is a timing
error, not a display preference. At the ends of the stack the window is
truncated rather than shifted for the same reason.

**Channel colour never carries meaning alone**: the UI labels each
channel with its colour's name, and the default sets were measured under all
three simulated deficiencies.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import numpy as np

__all__ = [
    "CHANNEL_COLORS",
    "MAX_AVERAGE",
    "PERCEPTUAL_COLORMAPS",
    "VALID_CHANNEL_COLORS",
    "ChannelView",
    "ImagingView",
    "auto_window",
    "average_range",
    "compose",
    "default_colors",
    "odd_average",
]

#: Channel colours by name, as 0-255 RGB. Additive primaries and secondaries,
#: which is what an overlay of fluorescence channels conventionally uses: two
#: co-localised signals add up to white rather than to an arbitrary blend.
CHANNEL_COLORS: dict[str, tuple[int, int, int]] = {
    "grey": (255, 255, 255),
    "green": (0, 255, 0),
    "magenta": (255, 0, 255),
    "cyan": (0, 255, 255),
    "yellow": (255, 255, 0),
    "red": (255, 0, 0),
    "blue": (0, 0, 255),
}


def _build_lut(stops: Sequence[tuple[int, int, int]]) -> np.ndarray:
    arr = np.asarray(stops, dtype=np.float64)
    xs = np.linspace(0.0, 1.0, len(arr))
    grid = np.linspace(0.0, 1.0, 256)
    cols = [np.clip(np.interp(grid, xs, arr[:, c]), 0.0, 255.0).astype(np.uint8) for c in range(3)]
    return np.column_stack(cols)


#: Perceptual single-channel false-colour lookup tables (256x3 uint8 RGB).
PERCEPTUAL_COLORMAPS: dict[str, np.ndarray] = {
    "viridis": _build_lut(
        ((68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98), (253, 231, 37))
    ),
    "magma": _build_lut(
        ((0, 0, 4), (81, 18, 124), (183, 55, 121), (252, 137, 97), (252, 253, 191))
    ),
    "inferno": _build_lut(
        ((0, 0, 4), (87, 16, 110), (188, 55, 84), (249, 142, 9), (252, 255, 164))
    ),
    "turbo": _build_lut(
        ((48, 18, 59), (40, 188, 235), (164, 252, 60), (251, 126, 33), (122, 4, 3))
    ),
}

VALID_CHANNEL_COLORS: frozenset[str] = frozenset(CHANNEL_COLORS) | frozenset(PERCEPTUAL_COLORMAPS)

#: Defaults by channel count. Green and magenta are the field's standard
#: two-channel pair and stay apart under every colour vision deficiency; the
#: third and fourth were chosen by the same measurement, not by hue spacing.
_DEFAULTS: tuple[str, ...] = ("green", "magenta", "cyan", "yellow")

#: Longest moving average offered. With the reader's raw-plane cache this keeps
#: a two-channel 512x512 stack inside its memory bound while sliding by one
#: read per frame during playback.
MAX_AVERAGE = 31

#: Contrast at +1 narrows the window 16x and at -1 widens it 16x.
_CONTRAST_OCTAVES = 4.0

#: Percentiles for the reference window: a hot or dead pixel must not set it.
_AUTO_PERCENTILES = (0.5, 99.5)


def default_colors(count: int, names: Sequence[str] = ()) -> tuple[str, ...]:
    """Return the default colour name for each of *count* channels.

    A channel the acquisition itself names by a colour -- a rig's "Green" and
    "Red" PMTs -- starts in that colour, so the overlay opens the way the lab
    reads it. Any other channel takes the positional default. Still only a
    default: the name stays apart from the display colour, which the user can
    change.
    """
    if count <= 1:
        positional: tuple[str, ...] = ("grey",) * max(count, 0)
    else:
        positional = tuple(_DEFAULTS[index % len(_DEFAULTS)] for index in range(count))
    named = [str(name).strip().lower() for name in names[:count]]
    return tuple(
        named[index] if index < len(named) and named[index] in CHANNEL_COLORS else colour
        for index, colour in enumerate(positional)
    )


@dataclasses.dataclass(frozen=True)
class ChannelView:
    """How one channel is shown: visibility, colour, and its display window."""

    visible: bool = True
    color: str = "grey"
    #: Reference window in raw pixel units; ``None`` until measured.
    auto_low: float | None = None
    auto_high: float | None = None
    #: -1..1, moving the window centre by up to its full reference width.
    brightness: float = 0.0
    #: -1..1, scaling the window width by up to 16x either way.
    contrast: float = 0.0

    @property
    def measured(self) -> bool:
        """Whether the reference window has been measured from data."""
        return self.auto_low is not None and self.auto_high is not None

    def window(self) -> tuple[float, float]:
        """Return the effective ``(low, high)`` in raw pixel units."""
        low = 0.0 if self.auto_low is None else float(self.auto_low)
        high = 1.0 if self.auto_high is None else float(self.auto_high)
        width = max(high - low, 1e-9)
        centre = (low + high) / 2.0 - _clamp(self.brightness) * width
        span = width * 2.0 ** (-_CONTRAST_OCTAVES * _clamp(self.contrast))
        return centre - span / 2.0, centre + span / 2.0

    def to_dict(self) -> dict[str, Any]:
        """Serialise for the session file."""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChannelView:
        """Read a stored channel, tolerating missing keys and unknown colours."""
        color = str(data.get("color", "grey"))
        low = data.get("auto_low")
        high = data.get("auto_high")
        return cls(
            visible=bool(data.get("visible", True)),
            color=color if color in VALID_CHANNEL_COLORS else "grey",
            auto_low=None if low is None else float(low),
            auto_high=None if high is None else float(high),
            brightness=_clamp(float(data.get("brightness", 0.0))),
            contrast=_clamp(float(data.get("contrast", 0.0))),
        )


@dataclasses.dataclass(frozen=True)
class ImagingView:
    """The display choices for one imaging stack."""

    channels: tuple[ChannelView, ...] = ()
    #: Frames in the centred moving average; always odd, 1 means none.
    average: int = 1
    #: Highlight under-exposed (cyan) and saturated (red) pixels at window bounds.
    show_clipping: bool = False

    @classmethod
    def for_channels(cls, count: int, names: Sequence[str] = ()) -> ImagingView:
        """Return the default view of a stack with *count* channels."""
        return cls(channels=tuple(ChannelView(color=c) for c in default_colors(count, names)))

    def fitted(self, count: int, names: Sequence[str] = ()) -> ImagingView:
        """Return this view with exactly *count* channels and a valid average.

        A stored view can disagree with the file it describes -- the file was
        re-exported with another channel, or the session was edited by hand --
        and that must not stop the stack from opening.
        """
        defaults = default_colors(count, names)
        channels = list(self.channels[:count])
        channels += [ChannelView(color=defaults[i]) for i in range(len(channels), count)]
        return ImagingView(
            channels=tuple(channels),
            average=odd_average(self.average),
            show_clipping=self.show_clipping,
        )

    def with_channel(self, index: int, channel: ChannelView) -> ImagingView:
        """Return a copy with channel *index* replaced."""
        channels = list(self.channels)
        channels[index] = channel
        return dataclasses.replace(self, channels=tuple(channels))

    def to_dict(self) -> dict[str, Any]:
        """Serialise for the session file."""
        return {
            "average": self.average,
            "show_clipping": self.show_clipping,
            "channels": [c.to_dict() for c in self.channels],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImagingView:
        """Read a stored view; an empty dict is the default view."""
        channels = tuple(ChannelView.from_dict(dict(c)) for c in data.get("channels", []))
        return cls(
            channels=channels,
            average=odd_average(int(data.get("average", 1))),
            show_clipping=bool(data.get("show_clipping", False)),
        )


def odd_average(frames: int) -> int:
    """Clamp a moving-average length to an odd number in ``[1, MAX_AVERAGE]``."""
    frames = min(max(int(frames), 1), MAX_AVERAGE)
    return frames if frames % 2 else frames - 1


def average_range(index: int, count: int, frames: int) -> range:
    """Frame indices averaged for the picture shown at *index*.

    Centred on *index* and truncated, never shifted, at either end of the stack.
    """
    half = odd_average(frames) // 2
    return range(max(index - half, 0), min(index + half + 1, count))


def auto_window(plane: np.ndarray) -> tuple[float, float]:
    """Measure a reference window from the finite pixels of *plane*."""
    finite = plane[np.isfinite(plane)] if plane.dtype.kind == "f" else plane.reshape(-1)
    if finite.size == 0:
        return 0.0, 1.0
    low, high = np.percentile(finite, _AUTO_PERCENTILES)
    low_value, high_value = float(low), float(high)
    if high_value <= low_value:
        # A flat plane would divide by zero; one count of width shows it flat.
        high_value = low_value + 1.0
    return low_value, high_value


def compose(
    planes: Sequence[tuple[np.ndarray, ChannelView]], *, show_clipping: bool = False
) -> np.ndarray:
    """Window each visible plane and add them into one 8-bit image.

    Returns a C-contiguous ``(H, W)`` array when the only plane is grey without
    clipping overlay -- a third of the bytes to convert and upload -- and
    ``(H, W, 3)`` RGB otherwise. NaN pixels show as black.
    """
    if not planes:
        raise ValueError("compose() needs at least one visible plane")
    if not show_clipping and len(planes) == 1 and planes[0][1].color == "grey":
        plane, channel = planes[0]
        return _to_byte(_windowed_255(plane, channel))

    height, width = planes[0][0].shape
    acc: list[np.ndarray | None] = [None, None, None]
    for plane, channel in planes:
        scaled = _windowed_255(plane, channel)
        lut = PERCEPTUAL_COLORMAPS.get(channel.color)
        if lut is not None:
            indices = (scaled + np.float32(0.5)).astype(np.uint8)
            nonfinite = ~np.isfinite(plane) if plane.dtype.kind == "f" else None
            for c_idx in range(3):
                mapped_c = lut[:, c_idx].astype(np.float32)[indices]
                if nonfinite is not None:
                    mapped_c[nonfinite] = 0.0
                prev = acc[c_idx]
                acc[c_idx] = mapped_c if prev is None else prev + mapped_c
        else:
            rgb = CHANNEL_COLORS.get(channel.color, CHANNEL_COLORS["grey"])
            for c_idx, weight in enumerate(rgb):
                if weight:
                    prev = acc[c_idx]
                    acc[c_idx] = scaled if prev is None else prev + scaled

    converted: dict[int, np.ndarray] = {}
    zero: np.ndarray | None = None
    planes_u8: list[np.ndarray] = []
    for buf in acc:
        if buf is None:
            if zero is None:
                zero = np.zeros((height, width), dtype=np.uint8)
            planes_u8.append(zero)
        else:
            key = id(buf)
            byte_plane = converted.get(key)
            if byte_plane is None:
                byte_plane = _to_byte(buf)
                converted[key] = byte_plane
            planes_u8.append(byte_plane)
    out = np.stack(planes_u8, axis=-1)

    if show_clipping:
        under = np.zeros((height, width), dtype=bool)
        over = np.zeros((height, width), dtype=bool)
        for plane, channel in planes:
            low, high = channel.window()
            finite = np.isfinite(plane)
            under |= finite & (plane <= low)
            over |= finite & (plane >= high)
        out[under & ~over] = (0, 170, 255)
        out[over] = (255, 45, 45)
    return out


def _windowed_255(plane: np.ndarray, channel: ChannelView) -> np.ndarray:
    low, high = channel.window()
    inv = np.float32(255.0 / (high - low))
    offset = np.float32(-low * (255.0 / (high - low)))
    buf = np.empty(plane.shape, dtype=np.float32)
    np.multiply(plane, inv, out=buf, casting="unsafe")
    buf += offset
    # IEEE-754 `fmax`/`fmin` ignore NaN operands in C SIMD, mapping NaN and <0 to 0
    # and >255 / +inf to 255 in two in-place vector passes without `nan_to_num`.
    np.fmax(buf, np.float32(0.0), out=buf)
    np.fmin(buf, np.float32(255.0), out=buf)
    return buf


def _to_byte(values_255: np.ndarray) -> np.ndarray:
    np.fmin(values_255, np.float32(255.0), out=values_255)
    values_255 += np.float32(0.5)
    return values_255.astype(np.uint8)


def _clamp(value: float) -> float:
    return min(max(float(value), -1.0), 1.0)
