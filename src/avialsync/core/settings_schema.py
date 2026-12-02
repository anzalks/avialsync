"""One declaration of everything that is configurable.

Real preferences already existed. They were spread across View-menu radio
groups and five separate ``QSettings("AvialSync", "AvialSync")`` construction
sites, so there was no way to see what could be changed, no way to reset one,
and no way to include them in a bug report.

This is the schema, not the storage: ``QSettings`` stays underneath. The
Preferences dialog is *generated* from these entries rather than hand-built,
because a hand-built dialog is how "Reset to default" gets forgotten for the
one setting that needed it.

Headless, like everything in ``core/``: a setting's key, type, default and help
text are facts about the application, not about Qt.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

__all__ = ["Setting", "SETTINGS", "setting_for", "settings_by_group", "GROUP_ORDER"]


@dataclasses.dataclass(frozen=True)
class Setting:
    """One configurable value."""

    #: ``QSettings`` key. Slash-separated, matching what already existed on
    #: disk so no user loses their preferences to this refactor.
    key: str
    label: str
    group: str
    default: Any
    #: ``bool``, ``int``, ``float``, or ``str``.
    kind: type
    help_text: str = ""
    #: For a str setting the user picks from, rather than types.
    choices: tuple[str, ...] = ()
    #: What each choice is called on screen, in `choices` order. The stored
    #: keys ("system", "compact", "") are identifiers, and Preferences used to
    #: show them raw, including a blank item for "no unit".
    choice_labels: tuple[str, ...] = ()
    #: Bounds for a numeric setting.
    minimum: float | None = None
    maximum: float | None = None
    #: Remembered state may be schema-owned without appearing in Preferences.
    visible: bool = True
    #: Where an earlier release stored this value. Read once when the current
    #: key holds nothing, so moving a setting never loses what a user chose.
    legacy_key: str = ""


#: Groups, in the order a Preferences dialog should show them: what people
#: change often first, storage last.
GROUP_ORDER = (
    "Appearance",
    "Playback",
    "Plots",
    "Overlays",
    "Video Display",
    "Wheel Setup",
    "Storage",
)


SETTINGS: tuple[Setting, ...] = (
    *(
        Setting(
            key=f"alignment/{key}",
            label=label,
            group="Appearance",
            default=default,
            kind=kind,
            help_text=help_text,
            visible=False,
        )
        for key, label, default, kind, help_text in (
            (
                "window_width",
                "Alignment window width",
                1060,
                int,
                "Remembered alignment window width.",
            ),
            (
                "window_height",
                "Alignment window height",
                720,
                int,
                "Remembered alignment window height.",
            ),
            (
                "advanced",
                "Alignment advanced controls",
                False,
                bool,
                "Remember expanded matching options.",
            ),
            (
                "fit_details",
                "Alignment fit details",
                False,
                bool,
                "Remember expanded result diagnostics.",
            ),
            (
                "manual_drift",
                "Alignment drift controls",
                False,
                bool,
                "Remember expanded manual drift controls.",
            ),
        )
    ),
    *(
        Setting(
            key=f"export/last_folder/{kind}",
            label=f"Last {kind.replace('-', ' ')} export folder",
            group="Storage",
            default="",
            kind=str,
            help_text="Folder last chosen for this kind of export.",
            visible=False,
        )
        for kind in (
            "changes",
            "annotation-grid",
            "snapshot",
            "clip",
            "stimulus-grid",
            "data-slice",
            "proxy",
        )
    ),
    # ── Appearance ───────────────────────────────────────────────────
    Setting(
        key="theme/preference",
        label="Theme",
        group="Appearance",
        default="system",
        kind=str,
        choices=("system", "light", "dark"),
        choice_labels=("System", "Light", "Dark"),
        help_text=(
            "System follows the platform, including its accent colour and any "
            "later change while AvialSync is open."
        ),
    ),
    Setting(
        key="font/preference",
        label="Font size",
        group="Appearance",
        default="system",
        kind=str,
        choices=("system", "small", "medium", "large", "extra_large"),
        choice_labels=("System", "Small", "Medium", "Large", "Extra large"),
        help_text=(
            "Scales every control relative to the platform's own font: Small 90%, "
            "Medium 115%, Large 130%, Extra large 150%."
        ),
    ),
    Setting(
        key="interface/density",
        label="Interface density",
        group="Appearance",
        default="compact",
        kind=str,
        choices=("compact", "comfortable"),
        choice_labels=("Compact", "Comfortable"),
        help_text="Choose the vertical spacing of data lanes and other compact surfaces.",
    ),
    Setting(
        key="timeline/compact_visible_lanes",
        label="Compact Data Streams rows",
        group="Appearance",
        default=10,
        kind=int,
        minimum=1,
        maximum=32,
        help_text=(
            "Maximum Data Streams lanes visible before vertical scrolling in compact density."
        ),
    ),
    Setting(
        key="timeline/comfortable_visible_lanes",
        label="Comfortable Data Streams rows",
        group="Appearance",
        default=8,
        kind=int,
        minimum=1,
        maximum=32,
        help_text=(
            "Maximum Data Streams lanes visible before vertical scrolling in comfortable density."
        ),
    ),
    Setting(
        key="inspector/page",
        label="Inspector page",
        group="Appearance",
        default="sources",
        kind=str,
        choices=("sources", "values", "messages", "changes", "props", "exports"),
        choice_labels=("Sources", "Values", "Log", "Edits", "Props", "Exports"),
        help_text="The inspector page shown when AvialSync opens; the last one used is kept.",
    ),
    Setting(
        key="palette/colour_vision_safe",
        label="Colour-vision-safe trace palette",
        group="Appearance",
        default=True,
        kind=bool,
        help_text=(
            "Use a palette whose colours stay distinguishable under the common "
            "forms of colour blindness. Evenly spaced hues do not."
        ),
    ),
    Setting(
        key="interface/toolbar_labels",
        label="Show text labels on video toolbar",
        group="Appearance",
        default=False,
        kind=bool,
        help_text=(
            "Show short text labels beside the glyph buttons under the video panes. "
            "Off by default to keep the toolbar compact on narrow displays."
        ),
    ),
    # ── Playback ─────────────────────────────────────────────────────
    Setting(
        key="playback/loop_ab",
        label="Loop the A–B range",
        group="Playback",
        default=True,
        kind=bool,
        help_text="Return to A when playback reaches B, instead of continuing.",
    ),
    Setting(
        key="playback/collapse_gaps",
        label="Collapse gaps without data",
        group="Playback",
        default=True,
        kind=bool,
        help_text=(
            "Draw the time no loaded source recorded anything -- between trials, or "
            "between files hours apart -- as a break, so the timeline and playback "
            "skip it. Timestamps are unchanged. Also in the View menu."
        ),
    ),
    # ── Plots ────────────────────────────────────────────────────────
    Setting(
        key="plot/live_presentation",
        label="Live plot presentation",
        group="Plots",
        # Scope is the only live presentation since D-057; offering Sweep here
        # (and a one-item combo above the plots) presented a choice that did
        # nothing. Kept, hidden, so the stored key stays owned by the schema.
        default="scope",
        kind=str,
        choices=("scope",),
        choice_labels=("Scope",),
        help_text="Live plots clear and restart at each page boundary.",
        visible=False,
    ),
    # ── Overlays ─────────────────────────────────────────────────────
    Setting(
        key="overlays/osd_detail",
        label="Video timecode detail",
        group="Overlays",
        default="compact",
        kind=str,
        choices=("compact", "full"),
        choice_labels=("Compact", "Full"),
        help_text=(
            "Compact shows time and frame, then resolution and bit depth; full adds rate, "
            "codec, pixel format and size. "
            "Hide it with View > Overlays."
        ),
    ),
    Setting(
        key="overlays/point_labels_default",
        label="Show body-part names by default",
        group="Overlays",
        default=False,
        kind=bool,
        help_text=(
            "Off by default: on a nine-point session the names cover the animal. "
            "A session's own setting overrides this."
        ),
    ),
    Setting(
        key="overlays/marker_radius",
        label="Tracking marker radius (px)",
        group="Overlays",
        default=5,
        kind=int,
        minimum=2,
        maximum=12,
        help_text=(
            "Radius in pixels of tracked body-part markers on video and 3D views. "
            "Use smaller values for fine joint inspection and larger values for presentations."
        ),
    ),
    Setting(
        key="overlays/confidence_threshold",
        label="Pose confidence threshold",
        group="Overlays",
        default=0.3,
        kind=float,
        minimum=0.0,
        maximum=1.0,
        help_text=(
            "Predictions with likelihood below this value are drawn as translucent "
            "dashed rings when Confidence cues are enabled."
        ),
    ),
    Setting(
        key="overlays/trail_frames",
        label="Motion trail length (frames)",
        group="Overlays",
        default=15,
        kind=int,
        minimum=1,
        maximum=120,
        help_text=(
            "Number of recent frames drawn behind each tracked point when Motion "
            "trails are enabled."
        ),
    ),
    Setting(
        key="overlays/stimulus_blinker_threshold",
        label="Stimulus blinker threshold",
        group="Overlays",
        default=0.5,
        kind=float,
        minimum=-1_000_000_000.0,
        maximum=1_000_000_000.0,
        help_text=(
            "Signal level at or above which a selected stimulus or TTL channel lights "
            "its colour-matched blinker circle on video panes and exports."
        ),
    ),
    Setting(
        key="overlays/stimulus_blinker_active_low",
        label="Stimulus blinker active-low (invert)",
        group="Overlays",
        default=False,
        kind=bool,
        help_text=(
            "Light the stimulus blinker when the selected channel falls at or below "
            "the threshold instead of rising above it."
        ),
    ),
    # ── Video Display ────────────────────────────────────────────────
    Setting(
        key="video/auto_levels_on_open",
        label="Choose display levels automatically",
        group="Video Display",
        default=False,
        kind=bool,
        help_text=(
            "For recordings deeper than 8 bits, pick black and white points "
            "from the first frame instead of showing the full range."
        ),
    ),
    # ── Wheel Setup ───────────────────────────────────────────────────
    Setting(
        key="wheel/bar_count",
        label="Remembered wheel bar count",
        group="Wheel Setup",
        default=0,
        kind=int,
        minimum=0,
        maximum=720,
        help_text=(
            "A count of zero forgets the reusable setup. Placed wheels stay with their recordings."
        ),
    ),
    Setting(
        key="wheel/units",
        label="Remembered wheel units",
        group="Wheel Setup",
        default="",
        kind=str,
        choices=("", "mm", "cm", "m"),
        choice_labels=("(none)", "mm", "cm", "m"),
        help_text="3D calibration units for the next wheel; check them against each recording.",
    ),
    Setting(
        key="wheel/radius",
        label="Remembered wheel radius",
        group="Wheel Setup",
        default=0.0,
        kind=float,
        minimum=0,
        maximum=1_000_000,
        help_text=(
            "Radius to the bar centres in the remembered units; zero measures it from clicks."
        ),
    ),
    # ── Storage ──────────────────────────────────────────────────────
    Setting(
        key="storage/autosave_minutes",
        label="Autosave every",
        group="Storage",
        default=2,
        kind=int,
        minimum=1,
        maximum=60,
        help_text=(
            "Minutes between automatic saves. An unsaved session is written to "
            "a recovery snapshot on the same interval."
        ),
    ),
    Setting(
        key="storage/offer_recovery_at_launch",
        label="Offer unsaved work at launch",
        group="Storage",
        default=False,
        kind=bool,
        help_text=(
            "Off by default, so the notification strip starts empty. The recovery "
            "snapshot is still written on every quit either way — nothing is lost, "
            "and unsaved work from the last run is always reachable from "
            "File → Recover Unsaved Work. Turn this on to be told about it in "
            "the notification strip at the next launch instead of going looking."
        ),
    ),
)

_BY_KEY = {setting.key: setting for setting in SETTINGS}


def setting_for(key: str) -> Setting | None:
    """Return the declared setting with *key*, if any."""
    return _BY_KEY.get(key)


def settings_by_group(extra: Sequence[Setting] = ()) -> dict[str, list[Setting]]:
    """Settings grouped for display, in :data:`GROUP_ORDER`.

    *extra* are the plugins' declared settings, already namespaced; their
    groups follow the application's own.
    """
    grouped: dict[str, list[Setting]] = {}
    for setting in (*SETTINGS, *extra):
        if not setting.visible:
            continue
        grouped.setdefault(setting.group, []).append(setting)
    ordered = {group: grouped[group] for group in GROUP_ORDER if group in grouped}
    # Anything in a group nobody listed still shows, at the end, rather than
    # vanishing from the dialog because the order tuple was not updated.
    for group, entries in grouped.items():
        ordered.setdefault(group, entries)
    return ordered
