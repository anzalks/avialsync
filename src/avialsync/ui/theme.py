"""Native-aware dark, light, and system appearance for AvialSync.

System appearance deliberately preserves Qt's platform palette and widget style.  That
means AvialSync follows the user's accent colour, contrast settings, and font choice
instead of imitating an operating-system theme with fixed colours.  The optional Dark
and Light appearances use a restrained palette while retaining that same accent. Theme
selection never changes widget geometry, input behaviour, view state, or playback state.
"""

from __future__ import annotations

import gc
import logging
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from avialsync.ui.app_settings import app_settings

logger = logging.getLogger(__name__)

THEME_DARK = "dark"
THEME_LIGHT = "light"
THEME_SYSTEM = "system"
FONT_SYSTEM = "system"
FONT_SMALL = "small"
FONT_MEDIUM = "medium"
FONT_LARGE = "large"
FONT_EXTRA_LARGE = "extra_large"
#: Relative to the platform font. Medium used to equal System and Large was
#: only 1.15, which is no help to a low-vision reader.
FONT_FACTORS = {
    FONT_SYSTEM: 1.0,
    FONT_SMALL: 0.9,
    FONT_MEDIUM: 1.15,
    FONT_LARGE: 1.3,
    FONT_EXTRA_LARGE: 1.5,
}

_system_palettes: dict[int, QPalette] = {}
_palette_listeners_installed: set[int] = set()
_applying_palette: set[int] = set()


class _NoAccent:
    """macOS was asked and has no explicit accent preference.

    A distinct value rather than a second flag beside `_macos_accent`: one memo
    means one thing to clear, so `_macos_accent = None` stays the whole way to
    invalidate the cache and a caller cannot reset half of it.
    """

    __slots__ = ()


#: Sentinel for "asked, and the answer was nothing".
_NO_ACCENT = _NoAccent()

#: The macOS accent preference: a colour, `_NO_ACCENT` when the user has set
#: none, or None when it has not been read since the last appearance change.
#:
#: "No explicit accent" is a real answer and by far the common one -- the key is
#: unset until someone picks a colour in System Settings -- so it is cached as
#: firmly as a colour. Storing only successes meant re-deriving it by forking
#: `defaults` on every call, from inside paint paths.
_macos_accent: QColor | _NoAccent | None = None
_system_fonts: dict[int, QFont] = {}
_font_scales: dict[int, float] = {}
_BASE_FONT_PROPERTY = "avialsync_base_font"
_FONT_FAMILY_PROPERTY = "avialsync_font_family"
_FONT_BOLD_PROPERTY = "avialsync_font_bold"


def font_scale(app: QApplication) -> float:
    """Return the selected application font scale for shared spacing tokens."""
    return _font_scales.get(id(app), 1.0)


def _is_dark_palette(palette: QPalette) -> bool:
    """Return whether a palette has a dark window surface."""
    return palette.color(QPalette.ColorRole.Window).lightnessF() < 0.5


def _color_scheme_hint(app: QApplication) -> Qt.ColorScheme:
    """Return what the platform itself says its appearance is.

    ``QStyleHints.colorScheme`` is the authoritative answer, and the only one
    that survives a style whose palette does not track the desktop: Fusion
    paints a light palette whatever a Linux session's preference is, so reading
    the scheme off ``Window`` lightness reports "light" on a dark desktop and
    the System preference silently follows nothing.

    It answers ``Unknown`` wherever no platform theme is reachable — the
    offscreen plugin, notably — and there the palette is the only
    evidence available, which is why the lightness test below is a fallback
    rather than dead code.
    """
    try:
        scheme = app.styleHints().colorScheme()
    except (AttributeError, RuntimeError):
        return Qt.ColorScheme.Unknown
    return scheme if isinstance(scheme, Qt.ColorScheme) else Qt.ColorScheme.Unknown


def system_is_dark(app: QApplication) -> bool:
    """Return whether the platform's own appearance is currently dark."""
    scheme = _color_scheme_hint(app)
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    return _is_dark_palette(_system_palette(app))


def _request_color_scheme(app: QApplication, dark: bool | None) -> None:
    """Ask Qt's own style to render dark, light, or whatever the platform says.

    A ``QPalette`` does not reach everything on screen. The Windows and macOS
    styles draw scrollbars, check indicators, combo popups and the window frame
    from native theme data that ignores palette roles, so an explicit dark
    palette under a style still rendering light left all of those light — which
    is precisely what "the colours only change in some places" looks like from
    the outside. ``setColorScheme`` is the supported way to move them, and it
    carries the title bar with it.

    ``None`` means "hand the decision back to the platform", which is what the
    System preference wants.

    Two properties of the call matter to the caller. It replaces the
    application palette *synchronously* and emits ``paletteChanged`` from
    inside itself, so it has to run under the ``_applying_palette`` guard and
    before our own surfaces go on. And it is absent before Qt 6.8 and inert
    under the offscreen plugin, so nothing may depend on it having worked —
    the palette we set afterwards is what actually carries the appearance.
    """
    hints = app.styleHints()
    setter = getattr(hints, "setColorScheme", None)
    if setter is None:
        return
    scheme = Qt.ColorScheme.Unknown
    if dark is True:
        scheme = Qt.ColorScheme.Dark
    elif dark is False:
        scheme = Qt.ColorScheme.Light
    try:
        setter(scheme)
    except (RuntimeError, TypeError):
        # An older Qt, or a platform theme that refuses the request. The
        # palette below still applies; only native-drawn chrome is left behind.
        logger.debug("Platform refused a colour-scheme request", exc_info=True)


def _system_palette(app: QApplication) -> QPalette:
    """Return the unmodified platform palette captured for *app*."""
    app_id = id(app)
    if app_id not in _system_palettes:
        _system_palettes[app_id] = QPalette(app.palette())
    return QPalette(_system_palettes[app_id])


def _system_font(app: QApplication) -> QFont:
    """Return the platform application font captured before user scaling."""
    app_id = id(app)
    if app_id not in _system_fonts:
        _system_fonts[app_id] = QFont(app.font())
    return QFont(_system_fonts[app_id])


def set_font_family(widget: QWidget, family: str) -> None:
    """Use *family* without opting a widget out of application font scaling."""
    widget.setProperty(_FONT_FAMILY_PROPERTY, family)
    font = QFont(widget.font())
    font.setFamily(family)
    widget.setFont(font)


def set_bold(widget: QWidget, bold: bool = True) -> None:
    """Emphasise *widget*'s text without cutting it off from the palette.

    Use this, never ``setStyleSheet("font-weight: bold;")``.

    Applying *any* stylesheet to a widget hands it to Qt's stylesheet style,
    which resolves every property the sheet does not mention from the style's
    own defaults rather than by inheriting the application palette. A sheet that
    sets only a font weight therefore also, silently, pins the text colour:
    measured, such a label resolves ``WindowText`` to ``#000000`` and renders
    black ink under a dark palette and a light one alike, while the plain label
    beside it follows both. That is most of what "the fonts don't change with
    the theme" looked like — bold headings staying black on a dark surface.

    Boldness is a font property, so it is set on the font, where it costs
    nothing and leaves the palette alone. The property is recorded for the same
    reason :func:`set_font_family` records its own: the font-size preference
    rebuilds each widget's font from a captured unscaled base, and anything not
    re-applied there is lost the first time the user changes text size.
    """
    widget.setProperty(_FONT_BOLD_PROPERTY, bold)
    font = QFont(widget.font())
    font.setBold(bold)
    widget.setFont(font)


def _scaled_font(font: QFont, factor: float) -> QFont:
    """Return *font* with its defined size scaled by the selected preference."""
    scaled = QFont(font)
    if scaled.pointSizeF() > 0:
        scaled.setPointSizeF(max(8.0, scaled.pointSizeF() * factor))
    elif scaled.pixelSize() > 0:
        scaled.setPixelSize(max(8, round(scaled.pixelSize() * factor)))
    return scaled


@contextmanager
def _collection_paused() -> Iterator[None]:
    """Hold Python's cyclic collector off for a block, restoring its prior state."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def _live_widgets(app: QApplication) -> list[QWidget]:
    """Return the widgets of *app* whose C++ objects still exist.

    Two hazards, and ``isValid`` only answers the second one.

    Building the list is itself a dereference. ``allWidgets`` copies a pointer
    list in C++, then wraps each pointer in a Python object one at a time, and
    wrapping allocates. An allocation can trip the cyclic collector, collecting
    a cycle can free a parentless widget along with its children, and the rest
    of the already-copied list still points at them — so the next wrap reads
    freed memory and the process dies with SIGSEGV. ``isValid`` cannot help:
    it needs a wrapper that this step is what produces. Hence two changes from
    the walk that crashed a macOS runner: the collector is held off across the
    snapshot, and the snapshot is rooted in the window trees rather than taken
    from Qt's global set, which keeps the pointers Qt hands over down to the
    handful of top-level widgets. Coverage is unchanged — a parentless QWidget
    *is* a top-level window in Qt, so every widget is a window or a descendant
    of one.

    The filter still runs, because setting a font during the walk that follows
    can free a later entry, and by then the entries are wrappers.
    """
    with _collection_paused():
        found: list[QWidget] = []
        seen: set[int] = set()
        for window in app.topLevelWidgets():
            for widget in (window, *window.findChildren(QWidget)):
                if id(widget) not in seen:
                    seen.add(id(widget))
                    found.append(widget)
    return [widget for widget in found if isValid(widget)]


def _capture_widget_base_fonts(app: QApplication) -> None:
    """Record live widget fonts before Qt propagates a new application font."""
    previous_factor = _font_scales.get(id(app), 1.0)
    for widget in _live_widgets(app):
        if not isValid(widget):
            continue
        base = widget.property(_BASE_FONT_PROPERTY)
        if not isinstance(base, QFont):
            base = _scaled_font(QFont(widget.font()), 1.0 / previous_factor)
            widget.setProperty(_BASE_FONT_PROPERTY, QFont(base))


def _apply_font_to_existing_widgets(app: QApplication, factor: float) -> None:
    """Scale live widgets from their unscaled base fonts without changing their roles."""
    for widget in _live_widgets(app):
        # Re-checked inside the loop as well as when the list was taken: each
        # setFont below can be what frees the next entry.
        if not isValid(widget):
            continue
        base = widget.property(_BASE_FONT_PROPERTY)
        if not isinstance(base, QFont):
            # A widget created after the preference was applied inherits the app
            # font; derive its unscaled base before applying the next preference.
            base = _scaled_font(QFont(widget.font()), 1.0 / _font_scales.get(id(app), 1.0))
            widget.setProperty(_BASE_FONT_PROPERTY, QFont(base))
        target = _scaled_font(base, factor)
        family = widget.property(_FONT_FAMILY_PROPERTY)
        if isinstance(family, str) and family:
            target.setFamily(family)
        # Re-applied for the same reason as the family: the base font was
        # captured before either was asked for, so neither survives being
        # rebuilt from it.
        emphasis = widget.property(_FONT_BOLD_PROPERTY)
        if isinstance(emphasis, bool):
            target.setBold(emphasis)
        widget.setFont(target)
    _font_scales[id(app)] = factor


def _accent(palette: QPalette, *, platform: bool = False) -> QColor:
    """Read the accent colour with a safe fallback.

    ``Accent`` is the platform's own answer where it has one: on macOS it is
    the colour the native checkboxes, sliders and tabs are drawn in, while
    ``Highlight`` is the dimmed *selection* colour — measured ``#314f78`` against
    an ``Accent`` of ``#0a60ff``. Reading ``Highlight`` made every selection,
    link and coverage span a muddy navy beside bright native controls.

    ``Accent`` silently defaults to ``Highlight`` and does not follow a later
    change to it, so it is only trusted where it means something: a palette
    that set it explicitly (the Dark and Light appearances do), the platform's
    own palette, and the System appearance, where the live palette *is* the
    platform's. Anywhere else ``Highlight`` remains the accent.
    """
    role = QPalette.ColorRole.Accent
    # Under System the live palette carries no explicit roles at all; one that
    # does was built by hand and states its accent through `Highlight`.
    platform_palette = _platform_owns_palette() and palette.resolveMask() == 0
    if platform or platform_palette or palette.isBrushSet(QPalette.ColorGroup.Active, role):
        accent = palette.color(role)
        if accent.isValid():
            return accent
    # A widget's palette never carries the application's resolve mask, so the
    # check above failed for every custom painter under Dark and Light: they
    # drew the dimmed selection colour (1.07:1 on the coverage lane) beside
    # native controls in the real accent. A widget palette that inherited the
    # application's Highlight inherited its explicit Accent too.
    inherited = _application_accent(palette)
    if inherited is not None:
        return inherited
    accent = palette.color(QPalette.ColorRole.Highlight)
    return accent if accent.isValid() else QColor("#0078d4")


def _application_accent(palette: QPalette) -> QColor | None:
    """The application palette's explicit Accent, when *palette* inherits it."""
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return None
    app_palette = app.palette()
    role = QPalette.ColorRole.Accent
    if not app_palette.isBrushSet(QPalette.ColorGroup.Active, role):
        return None
    highlight = QPalette.ColorRole.Highlight
    if palette.color(highlight) != app_palette.color(highlight):
        return None
    accent = app_palette.color(role)
    return accent if accent.isValid() else None


def _platform_owns_palette() -> bool:
    """Whether the System appearance is active, so the live palette is the platform's."""
    app = QApplication.instance()
    return app is not None and bool(app.property("avialsync_theme_native"))


_MACOS_ACCENT_COLORS = {
    -1: "#8e8e93",  # Graphite
    0: "#ff453a",  # Red
    1: "#ff9f0a",  # Orange
    2: "#ffd60a",  # Yellow
    3: "#30d158",  # Green
    4: "#0a84ff",  # Blue
    5: "#bf5af2",  # Purple
    6: "#ff375f",  # Pink
}


def system_accent(palette: QPalette, *, platform: bool = False) -> QColor:
    """Return the user's platform accent, including macOS's explicit preference.

    Qt exposes macOS's pale selection colour through ``Highlight`` on some
    versions, rather than the actual Accent Color selected in System Settings.
    ``AppleAccentColor`` is the authoritative setting for custom-painted UI.
    Pass ``platform=True`` when *palette* is the platform's own, so its
    ``Accent`` role is read even though nothing set it explicitly.
    """
    global _macos_accent
    if sys.platform == "darwin":
        if isinstance(_macos_accent, QColor):
            return QColor(_macos_accent)
        if _macos_accent is _NO_ACCENT:
            # Already asked, and the user has no explicit accent. That is the
            # default configuration, so this is the usual branch -- and before
            # it existed every caller paid a `fork`+`exec` for the same answer.
            # `evidence_color` sits in the plot repaint path, which made a
            # 128-row zoom spawn processes.
            return _accent(palette, platform=platform)
        # Set before the call, not after: every exit from here has asked.
        _macos_accent = _NO_ACCENT
        try:
            # The one subprocess in this codebase that does not splat
            # `runtime.no_window_kwargs()`, and deliberately: it is unreachable
            # off macOS, and those kwargs carry only Windows' CREATE_NO_WINDOW.
            # Splatting here would be dead code. If this call ever stops being
            # darwin-only, it needs them.
            result = subprocess.run(
                ["defaults", "read", "-g", "AppleAccentColor"],
                capture_output=True,
                text=True,
                check=True,
                timeout=0.2,
            )
            _macos_accent = QColor(_MACOS_ACCENT_COLORS[int(result.stdout.strip())])
            return QColor(_macos_accent)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            pass
    return _accent(palette, platform=platform)


# ── Derived colours for custom-painted evidence ──────────────────────────
#
# Qt has palette roles for surfaces, text, selection and links, and none for
# "this is a defect" or "this lane is not that lane".  Custom-painted widgets
# therefore used literal hex, which is how a tick tuned on a dark build turned
# into a smear on a light one and stopped following the user's accent entirely.
#
# What is fixed below is *hue* and nothing else.  Saturation and lightness are
# solved against the live surface on every call, so one constant renders as a
# pale mark on a dark panel and a deep one on a white panel, and a palette
# change moves it without anybody storing a second value.

#: Lightness a painted mark targets, per surface polarity.  Far enough from the
#: surface that a one-pixel tick is still visible, short of the pure white and
#: pure black that make thin marks shimmer on sub-pixel-rendered displays.
_MARK_LIGHTNESS_ON_DARK = 0.70
_MARK_LIGHTNESS_ON_LIGHT = 0.38

#: Saturation for a derived mark.  High enough to read as a colour rather than
#: as grey, low enough not to vibrate against a saturated accent.
_MARK_SATURATION = 0.58

#: The one colour convention worth keeping fixed: a defect is red, in every
#: theme and under every accent.  Everything else is derived from the accent.
_DEFECT_HUE = 0.995

#: Severity hues for transient status text, in turns: caution amber, alert
#: orange, defect red.  Deliberately ordered so the three read as a progression.
_CAUTION_HUE = 0.11
_ALERT_HUE = 0.05

#: How far apart two derived hues must stay to remain tellable apart.
_MIN_HUE_SEPARATION = 0.08

#: The identity mark, stated rather than derived, one step per surface.
#:
#: Every other lane here rotates from the user's accent, which put this mark
#: wherever their accent happened to send it -- magenta a quarter turn forward,
#: a status-like mint green a quarter back. Neither was a decision about what
#: an identity swap should look like. A muted violet is: no lane, status or
#: categorical marker in this application claims it.
#:
#: Validated as steps, not as one colour flipped: pale on the dark surface and
#: deeper on the light one, because pale and visible are the same thing on
#: black and opposite things on white. Measured against this application's own
#: marks on the dark surface -- CVD ΔE 11.5 (deutan) and 15.2 normal-vision
#: against the gap red and the busy amber, contrast above 3:1 on the surface.
_IDENTITY_DARK = (144, 133, 233)
_IDENTITY_LIGHT = (74, 58, 167)


#: How far an evidence surface sits from ``Window`` toward its opposite pole when
#: the platform's ``AlternateBase`` cannot be used. Matches the step between
#: ``Base`` and ``AlternateBase`` in the Dark and Light appearances.
_SURFACE_STEP = 0.05


def surface_color(palette: QPalette) -> QColor:
    """Return the surface custom-painted evidence is drawn on.

    ``AlternateBase``, unless it contradicts the window it sits in. macOS hands
    Qt a dark-appearance palette whose ``AlternateBase`` is an opaque
    ``#989898`` inside a ``#323232`` ``Window`` — measured. Taken at its word,
    the System appearance on a dark desktop filled the timeline lanes with a
    light grey slab, and every mark solved against it chose the ink meant for a
    light surface. A surface whose polarity disagrees with ``Window`` is
    therefore replaced by one stepped off ``Window`` instead.
    """
    alternate = palette.color(QPalette.ColorRole.AlternateBase)
    window = palette.color(QPalette.ColorRole.Window)
    if (alternate.lightnessF() < 0.5) == (window.lightnessF() < 0.5):
        return alternate
    return _neutral_against(palette, QPalette.ColorRole.Window, _SURFACE_STEP)


def _surface(palette: QPalette) -> QColor:
    """Return the surface custom-painted evidence is drawn on."""
    return surface_color(palette)


def on_surface(palette: QPalette, hue: float, saturation: float = _MARK_SATURATION) -> QColor:
    """Return a mark of *hue* whose lightness is solved against *palette*.

    This is what replaces a hex literal.  The caller states the meaning it wants
    a colour for; how light that has to be is a property of the surface, which
    only the live palette knows.
    """
    dark = _surface(palette).lightnessF() < 0.5
    lightness = _MARK_LIGHTNESS_ON_DARK if dark else _MARK_LIGHTNESS_ON_LIGHT
    return QColor.fromHslF(hue % 1.0, saturation, lightness)


def accent_hue(palette: QPalette) -> float:
    """Return the platform accent's hue, or a stable stand-in when it has none.

    ``hueF`` answers -1 for an achromatic colour, and macOS' Graphite accent is
    very nearly that.  Deriving a lane colour from -1 would silently produce the
    same colour for every lane, so a grey accent falls back to a fixed hue and
    the lanes stay tellable apart.
    """
    hue = system_accent(palette).hueF()
    return 0.58 if hue < 0.0 else float(hue)


def _separated(hue: float, avoid: float, minimum: float = _MIN_HUE_SEPARATION) -> float:
    """Return *hue* pushed away from *avoid* until they are distinguishable.

    Without this, a cyan accent rotates its derived message hue straight onto
    the defect red, and two lanes that mean opposite things paint identically.
    """
    distance = abs((hue - avoid + 0.5) % 1.0 - 0.5)
    if distance >= minimum:
        return hue % 1.0
    return (avoid + minimum) % 1.0


#: How far the data-coverage hue sits from the accent, in turns. Clear of the
#: messages lane opposite the accent and of the loop pins a third of a turn
#: either side, so no two timeline meanings share a hue.
_DATA_HUE_OFFSET = 1.0 / 6.0


def _data_hue(palette: QPalette) -> float:
    """Return the data-coverage hue: a sixth of a turn back from the accent.

    Forward instead when going back lands on the defect red -- an orange accent
    does -- rather than letting :func:`_separated` push it forward onto the
    accent itself, which would paint data and video coverage alike again.
    """
    base = accent_hue(palette)
    for hue in (base - _DATA_HUE_OFFSET, base + _DATA_HUE_OFFSET):
        if abs((hue - _DEFECT_HUE + 0.5) % 1.0 - 0.5) >= _MIN_HUE_SEPARATION:
            return hue % 1.0
    return (base + _DATA_HUE_OFFSET) % 1.0


def evidence_color(palette: QPalette, kind: str) -> QColor:
    """Return the colour for one timeline lane, derived from the live palette.

    Video coverage and sync keep the accent. Data coverage used to take the
    ``Link`` role, which is the accent at another lightness, so the two
    coverage rows differed only in how light the same blue was; it has its own
    hue now. The lanes that had no role to sit on -- defects and recorded
    messages -- are derived here instead of hardcoded.
    """
    if kind in {"video", "ttl", "sync"}:
        return system_accent(palette)
    if kind == "data":
        return on_surface(palette, _data_hue(palette))
    if kind == "gap":
        return on_surface(palette, _DEFECT_HUE)
    if kind == "message":
        # Opposite the accent, so it can never collide with the sync lane, then
        # pushed clear of the defect red so it cannot be misread as an error.
        return on_surface(palette, _separated(accent_hue(palette) + 0.5, _DEFECT_HUE))
    if kind == "identity":
        # Stated, not derived: see `_IDENTITY_DARK`. The lane draws a crossing
        # rather than a tick, so it never depends on this colour to be read.
        # The surface is read the same way `marker_color` reads it,
        # so a mark and a categorical marker cannot disagree about which
        # surface they are on.
        dark = _surface(palette).lightnessF() < 0.5
        return QColor(*(_IDENTITY_DARK if dark else _IDENTITY_LIGHT))
    return palette.color(QPalette.ColorRole.WindowText)


def status_color(palette: QPalette, severity: str) -> QColor:
    """Return the colour for a transient status message of *severity*."""
    if severity == "busy":
        return on_surface(palette, _CAUTION_HUE)
    if severity == "warning":
        return on_surface(palette, _ALERT_HUE)
    if severity == "error":
        return on_surface(palette, _DEFECT_HUE)
    return palette.color(QPalette.ColorRole.WindowText)


#: How many marker colours before the sequence repeats: the colour-vision-safe
#: palette's own length (:data:`avialsync.ui.cvd.OKABE_ITO`), so both palettes
#: cycle at the same point and switching between them never renumbers a trace.
MARKER_COLOR_COUNT = 6

#: Markers are more saturated than an evidence lane.  Measured, not guessed: at
#: the mark saturation used elsewhere the closest pair of the seven-hue wheel this
#: was measured on differs by
#: 0.14 in RGB, which is under the 0.15 two colours need to be tellable apart.
_MARKER_SATURATION = 0.8


def marker_color(palette: QPalette, index: int) -> QColor:
    """Return the *index*-th categorical marker colour for this palette.

    A categorical palette is not a theme colour: its job is to tell one marker
    from the next, so the hues are spread evenly around the wheel on purpose and
    do not track the accent — an accent-relative sequence would collapse toward
    the accent and stop distinguishing anything, which is the one thing it is
    for.

    Even spacing is also why this does not use :func:`_separated`: pushing one
    hue clear of the defect red destroys the spacing and shoves that marker into
    its neighbour. The sequence is offset by half a step instead, which keeps
    every gap equal *and* leaves no marker sitting exactly on the defect hue.
    Markers do not need to be told apart from a gap anyway — they are a
    different lane in a different widget, both of them labelled.

    What the palette does decide is how light each one is, so the sequence stays
    readable on a white plot background and on a black one. The literal list this
    replaces was tuned for a light background and washed out on a dark one.
    """
    from avialsync.ui.cvd import palette_for_surface

    if _colour_vision_safe():
        # Used as designed, not re-solved through `on_surface`. Most of this
        # palette's separation lives in the differences between its
        # lightnesses; normalising them collapses the worst pair from 0.094 to
        # 0.040, and normalising saturation too takes it to 0.004 -- measured.
        colours = palette_for_surface(_surface(palette).lightnessF() < 0.5)
        red, green, blue = colours[index % len(colours)]
        return QColor(red, green, blue)

    hue = (index % MARKER_COLOR_COUNT + 0.5) / MARKER_COLOR_COUNT
    return on_surface(palette, hue, saturation=_MARKER_SATURATION)


def _colour_vision_safe() -> bool:
    """Whether the colour-vision-safe palette is selected.

    Read here rather than passed in: every caller of `marker_color` would
    otherwise have to thread a preference through, and this is a preference
    about colour, which is what this module is for.
    """
    from avialsync.core.settings_schema import setting_for
    from avialsync.ui.preferences_dialog import read_setting

    setting = setting_for("palette/colour_vision_safe")
    return bool(read_setting(setting)) if setting is not None else True


def loop_pin_color(palette: QPalette, which: str) -> QColor:
    """Return the A or B loop-pin colour, both derived from the accent.

    A and B are a pair, so they are placed a fixed distance apart on the wheel
    rather than picked independently: whatever the accent, they stay as far from
    each other as they were designed to be.
    """
    base = accent_hue(palette)
    offset = 0.33 if which == "in" else 0.66
    return on_surface(palette, _separated(base + offset, _DEFECT_HUE))


# ── The plot canvas ──────────────────────────────────────────────────────
#
# pyqtgraph draws onto its own canvas rather than onto a Qt widget surface, so
# none of it is reached by a palette change: `setConfigOption` is read once when
# an item is constructed and never again.  That is why the graph background and
# the axis ticks stayed on whichever theme was current when the rows were built.
#
# The colours themselves are defined here, with every other colour in the
# application, and applied to live pyqtgraph objects by `ui/plot_theme.py`.
# Splitting it that way keeps pyqtgraph out of this module and keeps one
# authority for what a colour *means*.

#: How far the playhead is pushed from its canvas, as a fraction of the distance
#: to the opposite pole.  Further than any evidence mark: this is the one line
#: the eye has to find first.  Short of 1.0 because pure white and pure black
#: make a thin line shimmer on sub-pixel-rendered displays.
_PLAYHEAD_WEIGHT = 0.91

#: Weight and opacity of the wash marking where a source actually has data.
#: Low enough to read as a change of surface rather than as a drawn object.
_COVERAGE_WEIGHT = 0.83
_COVERAGE_ALPHA = 28

#: Grid opacity.  pyqtgraph strokes the grid in the axis colour, so this is the
#: whole of what keeps it a background rule instead of a second set of traces.
#: Background rules recede behind the traces: 0.18 outweighed a
#: trace in Light.
_GRID_ALPHA = 0.10
#: How far the axis line and tick marks move from text colour toward the canvas.
#: Tick numbers keep full text contrast; only the strokes lighten.
_RULE_TOWARD_CANVAS = 0.55


@dataclass(frozen=True)
class PlotColors:
    """Every colour one pyqtgraph canvas needs, solved against a live palette."""

    canvas: QColor
    """Graph background."""

    axis: QColor
    """Axis lines, tick marks, tick numbers, and axis titles."""

    playhead: QColor
    """The vertical line marking the current master time."""

    coverage: QColor
    """Translucent wash over the span a source has data for."""

    grid_alpha: float
    """Opacity for the background rules, as pyqtgraph's ``showGrid`` takes it."""

    rule: QColor
    """Axis lines and tick marks: text colour moved toward the canvas."""


def _canvas_is_dark(palette: QPalette) -> bool:
    """Return the polarity of the surface a plot is drawn on.

    ``Base`` rather than ``AlternateBase``: a plot canvas is a data surface, the
    same role a text view or a table gets, and it is what pyqtgraph is told to
    paint.  The two roles share a polarity in every theme here, so marks solved
    against either agree — but the one a mark actually sits on is the honest
    thing to solve against.
    """
    return palette.color(QPalette.ColorRole.Base).lightnessF() < 0.5


def _neutral_against(palette: QPalette, role: QPalette.ColorRole, weight: float) -> QColor:
    """Return an achromatic mark *weight* of the way from *role* to its opposite."""
    surface = palette.color(role).lightnessF()
    opposite = 1.0 if surface < 0.5 else 0.0
    return QColor.fromHslF(0.0, 0.0, surface + (opposite - surface) * max(0.0, min(1.0, weight)))


def neutral_on_canvas(palette: QPalette, weight: float) -> QColor:
    """Return an achromatic mark *weight* of the way from the canvas to its opposite.

    The counterpart to :func:`on_surface` for marks that must carry no hue:
    structure rather than meaning — a rule, an outline, a bone, the playhead.

    ``weight`` is stated relative to the canvas rather than as an absolute
    lightness, which is what makes one constant correct on both surfaces: 0.2 is
    a faint rule whether the canvas is white or near-black, where a literal
    ``#c8c8c8`` is a faint rule on one and a bright line on the other.
    """
    return _neutral_against(palette, QPalette.ColorRole.Base, weight)


#: The rule marking a draggable pane boundary, and the same rule under the
#: pointer.  Quiet enough to read as structure rather than as content, and far
#: enough apart that the boundary answers when you approach it.
_SEPARATOR_WEIGHT = 0.20
_SEPARATOR_WEIGHT_ACTIVE = 0.48


def separator_color(palette: QPalette, *, active: bool = False) -> QColor:
    """Return the colour of the rule marking a boundary the user can drag.

    Solved against ``Window`` rather than ``Base``: a splitter handle sits on
    the window surface, between panes, not on a data surface.

    Deliberately quieter than the grip it replaces. Qt's own splitter handle is
    not faint — measured, its centre grip reaches a lightness contrast of 0.31
    on the Dark appearance and 0.22 on Light — it is *short*: 12 of 600 columns
    dark, 6 of 600 light, a ~16 px speck in the middle of a boundary the width
    of the window. That reads as a smudge rather than as an edge, which is why
    the workspace looked like it had no separators at all. A rule that runs the
    whole length says "this is a boundary" with far less contrast than a mark
    that has to be noticed on its own, so this trades intensity for extent.
    """
    weight = _SEPARATOR_WEIGHT_ACTIVE if active else _SEPARATOR_WEIGHT
    return _neutral_against(palette, QPalette.ColorRole.Window, weight)


def playhead_color(palette: QPalette) -> QColor:
    """Return the colour of the vertical line marking the current time.

    Achromatic, and deliberately: the playhead is the one mark on a plot that
    must never be mistaken for data, and every colour this application gives a
    trace, a lane, or a marker is chromatic.  Neutral is therefore the only
    choice that cannot collide with a channel colour however many channels are
    loaded, and it takes the strongest contrast against the canvas while it is
    there.

    This replaces a literal yellow, which was legible on the dark canvas it was
    chosen against and washed out to near-invisible on a white one.
    """
    return neutral_on_canvas(palette, _PLAYHEAD_WEIGHT)


#: Weight of the rule marking where a source's data starts and ends. Quieter
#: than the playhead and the traces: it is the edge of the coverage wash.
_COVERAGE_EDGE_WEIGHT = 0.45


def coverage_edge_color(palette: QPalette) -> QColor:
    """Return the colour of the rules bounding a source's coverage wash.

    Stated because pyqtgraph would otherwise draw them in its own default
    ``(200, 200, 100)`` olive — the only yellow on the plot, which read as a
    data mark at the end of every row in both appearances.
    """
    return neutral_on_canvas(palette, _COVERAGE_EDGE_WEIGHT)


def coverage_color(palette: QPalette) -> QColor:
    """Return the translucent wash marking where a source has data.

    Lighter than a dark canvas and darker than a light one; the literal white it
    replaces did the first and vanished into the second.
    """
    wash = neutral_on_canvas(palette, _COVERAGE_WEIGHT)
    wash.setAlpha(_COVERAGE_ALPHA)
    return wash


def trace_color(palette: QPalette, index: int) -> QColor:
    """Return the *index*-th channel trace colour for this palette.

    A trace is a categorical mark on a canvas, which is exactly what
    :func:`marker_color` already solves — including the colour-vision-safe
    palette and the lightness flip between surfaces.  Routing through it is what
    stops the plot growing a second, quietly diverging colour sequence; the
    literal four-colour list this replaces was tuned for a light canvas.
    """
    return marker_color(palette, index)


def plot_colors(palette: QPalette) -> PlotColors:
    """Return the full canvas colour set derived from *palette*."""
    return PlotColors(
        canvas=palette.color(QPalette.ColorRole.Base),
        axis=palette.color(QPalette.ColorRole.Text),
        playhead=playhead_color(palette),
        coverage=coverage_color(palette),
        grid_alpha=_GRID_ALPHA,
        rule=_toward(
            palette.color(QPalette.ColorRole.Text),
            palette.color(QPalette.ColorRole.Base),
            _RULE_TOWARD_CANVAS,
        ),
    )


def _toward(colour: QColor, target: QColor, amount: float) -> QColor:
    """*colour* moved *amount* of the way to *target*, channel by channel."""
    return QColor.fromRgbF(
        colour.redF() + (target.redF() - colour.redF()) * amount,
        colour.greenF() + (target.greenF() - colour.greenF()) * amount,
        colour.blueF() + (target.blueF() - colour.blueF()) * amount,
    )


def _inherited_palette(widget: QWidget) -> QPalette:
    """Return the palette *widget* would have if it carried no stylesheet.

    Built from the application palette rather than read off the widget or its
    ancestors. A stylesheet pins its widget's palette — one that names a
    ``color`` writes it into the widget's own palette, where it survives even
    clearing the sheet — and ancestors are no better a source while a theme
    switch is in flight: measured, they still answer with the outgoing theme
    when ``paletteChanged`` fires and after a zero-delay timer too. The
    application palette is already the new one. Roles an ancestor sets locally
    are layered on top, outermost first, so a deliberate local palette still
    wins exactly as inheritance would have it.
    """
    chain: list[QWidget] = []
    ancestor = widget.parentWidget()
    while ancestor is not None:
        chain.append(ancestor)
        ancestor = ancestor.parentWidget()
    palette = QPalette(QApplication.palette(widget))
    for ancestor in reversed(chain):
        if ancestor.testAttribute(Qt.WidgetAttribute.WA_SetPalette) and not ancestor.styleSheet():
            palette = ancestor.palette().resolve(palette)
    return palette


class _PaletteStyleFollower(QObject):
    """Re-runs a widget's stylesheet builder whenever its palette changes.

    Listening on the widget alone is not enough, and for a theme switch it hears
    nothing at all. Measured: once a widget carries a stylesheet, Qt's stylesheet
    style pins its palette, and ``app.setPalette`` then delivers neither
    ``PaletteChange`` nor ``ApplicationPaletteChange`` to it. Every follower
    therefore froze at the theme it was built under — white channel names on the
    Light surface after starting Dark. The application's ``paletteChanged`` is
    what a theme switch reliably emits, so that is the trigger. The widget's
    own ``PaletteChange`` still matters — it is what arrives when the widget is
    reparented under a differently-paletted ancestor.

    Either way the colours come from :func:`_inherited_palette`, never from the
    widget: its own palette is the one the sheet pinned, and reading it fed the
    previous theme's colour straight back into the new sheet.
    """

    def __init__(self, widget: QWidget, build: Callable[[QPalette], str]) -> None:
        super().__init__(widget)
        self._widget = widget
        self._build = build
        self._applying = False
        widget.installEventFilter(self)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            # A bound method of a QObject: Qt drops the connection when the
            # follower dies with its widget.
            app.paletteChanged.connect(self._on_application_palette)  # type: ignore[arg-type]
        self._apply()

    def _apply(self) -> None:
        if self._applying or not isValid(self._widget):
            return
        self._applying = True
        try:
            self._widget.setStyleSheet(self._build(_inherited_palette(self._widget)))
        finally:
            self._applying = False

    def _on_application_palette(self, _palette: QPalette) -> None:
        self._apply()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.PaletteChange:
            self._apply()
        return False


def follow_palette(widget: QWidget, build: Callable[[QPalette], str]) -> None:
    """Keep *widget*'s stylesheet derived from the live palette.

    Qt re-resolves palette *roles* when the appearance changes, but a stylesheet
    is a literal from the moment it is set — nothing re-runs the f-string that
    produced it. That is why every hardcoded ``setStyleSheet("color: #...")``
    in this application froze at whichever theme was current when the widget was
    built, and stayed there through a light/dark switch.

    Prefer :meth:`QWidget.setForegroundRole` where a plain palette role will do;
    it needs no helper at all. Use this for the cases a role cannot express —
    a severity colour, an attention badge — so they still follow the theme.

    The follower is parented to the widget, so it dies with it.
    """
    _PaletteStyleFollower(widget, build)


def refollow(widget: QWidget) -> None:
    """Re-run *widget*'s :func:`follow_palette` builder now, after its inputs changed.

    For a builder that reads state besides the palette, such as a severity. The
    tempting shortcut — building the sheet again from ``widget.palette()`` — is
    the bug this exists to prevent: that palette is the one the previous sheet
    pinned, so an info message after a busy one came out in the busy amber.
    """
    for follower in widget.findChildren(
        _PaletteStyleFollower, options=Qt.FindChildOption.FindDirectChildrenOnly
    ):
        follower._apply()


#: Lightness a link is held to, per surface. The accent itself is the user's
#: choice of hue, not a promise of legibility: the default macOS blue is a dark
#: navy on the Dark surface and a yellow accent is unreadable on white.
_LINK_MIN_LIGHTNESS_ON_DARK = 0.68
_LINK_MAX_LIGHTNESS_ON_LIGHT = 0.42


def _link_color(accent: QColor, dark: bool) -> QColor:
    """Return the accent at a lightness text can be read at on the surface."""
    hue, saturation, lightness = accent.hslHueF(), accent.hslSaturationF(), accent.lightnessF()
    if dark:
        lightness = max(lightness, _LINK_MIN_LIGHTNESS_ON_DARK)
    else:
        lightness = min(lightness, _LINK_MAX_LIGHTNESS_ON_LIGHT)
    return QColor.fromHslF(max(0.0, hue), saturation, lightness)


def _palette_with_surfaces(dark: bool, accent: QColor) -> QPalette:
    """Build an explicit appearance while retaining the platform accent colour.

    Every role is stated, the bevel roles included. ``QPalette()`` copies the
    *current* application palette, so a role left unset is whatever the
    platform or the previous appearance said: measured, ``Dark`` stayed the
    platform's ``#bfbfbf`` under both appearances, which is a near-white rule
    on the Dark surface wherever a frame or separator is drawn from it.
    """
    p = QPalette()
    if dark:
        p.setColor(QPalette.ColorRole.Window, QColor("#1e1e1e"))
        p.setColor(QPalette.ColorRole.WindowText, QColor("#f0f0f0"))
        p.setColor(QPalette.ColorRole.Base, QColor("#282828"))
        p.setColor(QPalette.ColorRole.AlternateBase, QColor("#333333"))
        p.setColor(QPalette.ColorRole.Text, QColor("#f0f0f0"))
        p.setColor(QPalette.ColorRole.Button, QColor("#303030"))
        p.setColor(QPalette.ColorRole.ButtonText, QColor("#f0f0f0"))
        p.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
        p.setColor(QPalette.ColorRole.ToolTipBase, QColor("#2d2d2d"))
        p.setColor(QPalette.ColorRole.ToolTipText, QColor("#f5f5f5"))
        p.setColor(QPalette.ColorRole.PlaceholderText, QColor("#9a9a9a"))
        p.setColor(QPalette.ColorRole.Highlight, accent.darker(160))
        p.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        # Bevels, lightest to darkest, as Qt's styles expect them ordered.
        p.setColor(QPalette.ColorRole.Light, QColor("#4a4a4a"))
        p.setColor(QPalette.ColorRole.Midlight, QColor("#3c3c3c"))
        p.setColor(QPalette.ColorRole.Mid, QColor("#262626"))
        p.setColor(QPalette.ColorRole.Dark, QColor("#181818"))
        p.setColor(QPalette.ColorRole.Shadow, QColor("#000000"))
        disabled = QColor("#8a8a8a")
    else:
        p.setColor(QPalette.ColorRole.Window, QColor("#f5f5f5"))
        p.setColor(QPalette.ColorRole.WindowText, QColor("#1b1b1b"))
        p.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        p.setColor(QPalette.ColorRole.AlternateBase, QColor("#eeeeee"))
        p.setColor(QPalette.ColorRole.Text, QColor("#1b1b1b"))
        p.setColor(QPalette.ColorRole.Button, QColor("#ededed"))
        p.setColor(QPalette.ColorRole.ButtonText, QColor("#1b1b1b"))
        p.setColor(QPalette.ColorRole.BrightText, QColor("#000000"))
        p.setColor(QPalette.ColorRole.ToolTipBase, QColor("#ffffff"))
        p.setColor(QPalette.ColorRole.ToolTipText, QColor("#1b1b1b"))
        p.setColor(QPalette.ColorRole.PlaceholderText, QColor("#707070"))
        p.setColor(QPalette.ColorRole.Highlight, accent)
        p.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        p.setColor(QPalette.ColorRole.Light, QColor("#ffffff"))
        p.setColor(QPalette.ColorRole.Midlight, QColor("#f2f2f2"))
        p.setColor(QPalette.ColorRole.Mid, QColor("#b4b4b4"))
        p.setColor(QPalette.ColorRole.Dark, QColor("#9a9a9a"))
        p.setColor(QPalette.ColorRole.Shadow, QColor("#5a5a5a"))
        disabled = QColor("#747474")

    # Stated, so native controls, custom paint and `system_accent` agree on one
    # colour instead of the platform's selection tint standing in for it.
    p.setColor(QPalette.ColorRole.Accent, accent)
    link = _link_color(accent, dark)
    p.setColor(QPalette.ColorRole.Link, link)
    p.setColor(QPalette.ColorRole.LinkVisited, link)
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        p.setColor(QPalette.ColorGroup.Disabled, role, disabled)
    return p


def _install_system_appearance_listener(app: QApplication) -> None:
    """Follow platform palette changes while the System preference is active."""
    app_id = id(app)
    if app_id in _palette_listeners_installed:
        return
    _palette_listeners_installed.add(app_id)

    def on_palette_changed(palette: QPalette) -> None:
        global _macos_accent
        if app_id in _applying_palette or current_preference() != THEME_SYSTEM:
            return
        _macos_accent = None
        _system_palettes[app_id] = QPalette(palette)
        _apply(app, THEME_SYSTEM, persist=False)

    def on_scheme_changed(_scheme: Qt.ColorScheme) -> None:
        """Follow a desktop switching between light and dark.

        Distinct from ``paletteChanged`` and not redundant with it: a style
        whose palette does not track the desktop reports the scheme change and
        no palette change at all, so following only the palette meant the System
        preference sat on whichever appearance was current at launch.
        """
        global _macos_accent
        if app_id in _applying_palette or current_preference() != THEME_SYSTEM:
            return
        _macos_accent = None
        _system_palettes[app_id] = QPalette(app.palette())
        _apply(app, THEME_SYSTEM, persist=False)

    app.paletteChanged.connect(on_palette_changed)  # type: ignore[arg-type]
    scheme_changed = getattr(app.styleHints(), "colorSchemeChanged", None)
    if scheme_changed is not None:
        scheme_changed.connect(on_scheme_changed)


def _apply(app: QApplication, pref: str, *, persist: bool) -> None:
    """Apply *pref* without duplicating preference persistence logic."""
    native = pref == THEME_SYSTEM
    app_id = id(app)
    _applying_palette.add(app_id)
    try:
        # Before anything else, so that the first capture of the platform
        # palette is the pristine one. On a first launch straight into Dark the
        # scheme request below has already replaced `app.palette()` by the time
        # anyone asks, and the "system" palette would have been recorded as
        # Qt's dark one — which is where the platform accent is read from.
        system_palette = _system_palette(app)
        # Then the scheme, which the explicit appearances need so that Qt's own
        # style renders its native chrome to match.
        _request_color_scheme(app, None if native else pref == THEME_DARK)
        dark = system_is_dark(app) if native else pref == THEME_DARK
        # Before the palette, not after: `setPalette` delivers the change to
        # every widget, and a widget repainting from it asks `is_dark()` what
        # appearance it is repainting *into*. Setting these afterwards answered
        # with the outgoing theme for the length of one repaint.
        app.setProperty("avialsync_theme_dark", dark)
        app.setProperty("avialsync_theme_native", native)
        if native:
            # A *default-constructed* palette, not the one we captured.
            #
            # `QPalette` carries a resolve mask of which roles were set
            # explicitly, and `setPalette` overrides exactly those. An empty
            # mask therefore means "I override nothing", and Qt goes back to
            # resolving the application palette from the platform theme — live,
            # so a later desktop switch moves it.
            #
            # Re-applying the captured palette instead is what broke returning
            # to System. Once any explicit palette has been set, Qt stops
            # re-deriving `app.palette()` from the platform, so the capture
            # taken here read back our *own* outgoing appearance and was then
            # re-applied as though it were the desktop's: Dark→System and
            # Light→System both left the window exactly as it was, while a
            # fresh launch into System was correct because nothing had
            # overridden the palette yet. Measured: on a dark desktop, after an
            # explicit Light, `app.palette()` still answered `#f5f5f5` and
            # `setColorScheme(Unknown)` did not move it.
            app.setPalette(QPalette())
            # Now that Qt owns it again, this is genuinely the platform's, and
            # it is where the accent for the explicit appearances comes from.
            _system_palettes[app_id] = QPalette(app.palette())
        else:
            app.setPalette(
                _palette_with_surfaces(dark, system_accent(system_palette, platform=True))
            )
        # A QApplication stylesheet wraps Qt's native style and selector rules can alter
        # control metrics and interaction affordances.  Palette roles cover all allowed
        # theme variation (surfaces, text, selection, accent, and tooltips) without
        # changing seek/scrollbar/splitter geometry or platform control behaviour.
        app.setStyleSheet("")
    finally:
        _applying_palette.discard(app_id)

    if persist:
        app_settings().setValue("theme/preference", pref)


def apply_theme(app: QApplication, pref: str = THEME_SYSTEM) -> None:
    """Apply and persist System, Dark, or Light appearance.

    System follows Qt's platform palette, including a live system palette update when
    Qt reports one.  Explicit appearances keep the platform accent but set their own
    readable surface colours.
    """
    if pref not in (THEME_SYSTEM, THEME_DARK, THEME_LIGHT):
        pref = THEME_SYSTEM
    _install_system_appearance_listener(app)
    _apply(app, pref, persist=True)


def apply_font_size(app: QApplication, pref: str = FONT_SYSTEM) -> None:
    """Apply and persist a system-relative font preference to live and future widgets."""
    factors = FONT_FACTORS
    if pref not in factors:
        pref = FONT_SYSTEM
    font = _system_font(app)
    if pref != FONT_SYSTEM:
        point_size = font.pointSizeF()
        if point_size <= 0:
            point_size = 12.0
        font.setPointSizeF(max(8.0, point_size * factors[pref]))
    _capture_widget_base_fonts(app)
    app.setFont(font)
    # Applied here rather than from a zero-delay timer. Deferring it coalesced
    # rapid preference changes, which a menu action does not need, and bought
    # that with a window in which the callback could run after the widgets it
    # walks — or the application itself — had been torn down, which is a
    # segfault rather than an exception. `setFont` has already
    # propagated synchronously by this point, so there is nothing to wait for.
    _apply_font_to_existing_widgets(app, factors[pref])
    app_settings().setValue("font/preference", pref)


def load_saved_font_size(app: QApplication) -> str:
    """Apply the saved font-size preference and return its normalized value."""
    pref = current_font_preference()
    apply_font_size(app, pref)
    return pref


def load_saved_theme(app: QApplication) -> str:
    """Apply the saved preference and return its normalized value."""
    install_accent_tick_style(app)
    raw = app_settings().value("theme/preference", THEME_SYSTEM)
    if isinstance(raw, bool):
        pref = THEME_DARK if raw else THEME_LIGHT
    elif raw in (THEME_DARK, THEME_LIGHT, THEME_SYSTEM):
        pref = raw
    else:
        pref = THEME_SYSTEM
    apply_theme(app, pref)
    return pref


def current_preference() -> str:
    """Return the persisted preference, normalized for legacy settings."""
    raw = app_settings().value("theme/preference", THEME_SYSTEM)
    if isinstance(raw, bool):
        return THEME_DARK if raw else THEME_LIGHT
    return raw if raw in (THEME_DARK, THEME_LIGHT, THEME_SYSTEM) else THEME_SYSTEM


def current_font_preference() -> str:
    """Return the persisted font-size preference."""
    raw = app_settings().value("font/preference", FONT_SYSTEM)
    return raw if raw in FONT_FACTORS else FONT_SYSTEM


def is_dark() -> bool:
    """Return whether the currently resolved application appearance is dark."""
    app = QApplication.instance()
    if app is not None:
        return bool(app.property("avialsync_theme_dark"))
    return current_preference() == THEME_DARK


def accent_tick_color(
    palette: QPalette,
    *,
    surface_role: QPalette.ColorRole = QPalette.ColorRole.Base,
) -> QColor:
    """Return the shared accent colour used for check ticks on *surface_role*."""
    from avialsync.ui.tick_style import accent_tick_color as _resolve

    return _resolve(palette, surface_role=surface_role)


def install_accent_tick_style(app: QApplication) -> None:
    """Install the metric-preserving accent checkmark style on *app* once."""
    from avialsync.ui.tick_style import install_accent_tick_style as _install

    _install(app)


def stimulus_preview_colors(palette: QPalette) -> tuple[QColor, QColor, QColor, QColor]:
    """Return ``(trace_low, trace_high, threshold, selected_event)`` for stimulus timelines."""
    canvas = palette.color(QPalette.ColorRole.Base)
    high = trace_color(palette, 0)
    low = _toward(high, canvas, 0.32)
    threshold = status_color(palette, "warning")
    selected = trace_color(palette, 1)
    return low, high, threshold, selected


def swatch_outline_color() -> QColor:
    """Translucent neutral border keeping colour swatches legible on light and dark menus."""
    return QColor(0, 0, 0, 170)


def demo_splash_halo_color() -> QColor:
    """Translucent dark halo backing callout strokes over a captured workspace screenshot."""
    return QColor(10, 12, 16, 185)


def demo_splash_dim_color() -> QColor:
    """Translucent veil dimming non-spotlighted regions on the demo guide screenshot."""
    return QColor(8, 10, 14, 132)


def demo_callout_ink(fill: QColor) -> QColor:
    """High-contrast badge numeral ink against *fill*."""
    return QColor(15, 17, 22) if fill.lightnessF() > 0.56 else QColor(250, 250, 252)
