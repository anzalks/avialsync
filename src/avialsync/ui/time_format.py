"""Time display mode enum and single formatting authority.

All time-displaying widgets must call format_time() — never format inline.
Numbers follow one policy: a full stop as the decimal separator and no
digit grouping, everywhere the application shows or accepts a number.
"""

from __future__ import annotations

import datetime
from enum import Enum, auto

from PySide6.QtCore import QLocale


def number_locale() -> QLocale:
    """The locale every number is shown in: C digits, full stop, no grouping."""
    locale = QLocale.c()
    locale.setNumberOptions(QLocale.NumberOption.OmitGroupSeparator)
    return locale


def apply_number_locale() -> None:
    """Make :func:`number_locale` Qt's default, before any widget is built.

    Spin boxes and validators read the default locale when they are created;
    pyqtgraph's tick labels and the readouts already use Python formatting,
    which is the same full stop. One default reaches every widget, so no
    control can be left showing the operating system's separator.
    """
    QLocale.setDefault(number_locale())


def format_rate(rate_hz: float) -> str:
    """A frame or sample rate for reading: ``30.0``, or ``29.97`` when tenths hide it.

    One decimal is enough to tell rates apart, except where the second decimal
    is the difference -- 29.97 against 30 is 3.6 s an hour -- so it is shown
    only then.
    """
    value = float(rate_hz)
    return f"{value:.1f}" if abs(value - round(value, 1)) < 0.005 else f"{value:.2f}"


def format_number(value: float, decimals: int) -> str:
    """Format *value* with *decimals* places under the number policy."""
    return number_locale().toString(float(value), "f", decimals)


class TimeDisplayMode(Enum):
    RELATIVE = auto()  # HH:MM:SS.fff from master-clock zero
    UTC = auto()  # absolute UTC wall clock
    LOCAL_TOD = auto()  # local time-of-day


def format_time(t_seconds: float, mode: TimeDisplayMode, t_epoch: float = 0.0) -> str:
    """Format *t_seconds* according to *mode*.

    t_epoch is the Unix epoch of master-clock zero.  When 0.0 (unknown),
    RELATIVE is used regardless of the requested mode.
    """
    if mode == TimeDisplayMode.RELATIVE or t_epoch == 0.0:
        return _fmt_relative(t_seconds)
    abs_t = t_epoch + t_seconds
    dt = datetime.datetime.fromtimestamp(abs_t, tz=datetime.UTC)
    if mode == TimeDisplayMode.UTC:
        ms = dt.microsecond // 1000
        return dt.strftime("%H:%M:%S.") + f"{ms:03d} UTC"
    local_dt = dt.astimezone()
    ms = local_dt.microsecond // 1000
    return local_dt.strftime("%H:%M:%S.") + f"{ms:03d}"


def _fmt_relative(t: float) -> str:
    """Format signed elapsed time without wrapping negative values by a day."""
    total_milliseconds = round(abs(t) * 1000)
    hours, remainder = divmod(total_milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    sign = "-" if t < 0 else ""
    return f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def _wall_clock_to_master(
    hours: int,
    minutes: int,
    seconds: float,
    t_epoch: float,
    *,
    use_utc: bool,
) -> float | None:
    if not (0 <= hours < 24 and 0 <= minutes < 60 and 0.0 <= seconds < 60.0):
        return None
    tz = (
        datetime.UTC
        if use_utc
        else datetime.datetime.fromtimestamp(t_epoch, tz=datetime.UTC).astimezone().tzinfo
    )
    anchor = datetime.datetime.fromtimestamp(t_epoch, tz=tz)
    whole_s = int(seconds)
    usec = min(999_999, max(0, round((seconds - whole_s) * 1_000_000)))
    target = anchor.replace(hour=hours, minute=minutes, second=whole_s, microsecond=usec)
    delta = target.timestamp() - t_epoch
    if delta < -43_200.0:
        delta += 86_400.0
    return delta


def parse_time_input(
    text: str,
    mode: TimeDisplayMode = TimeDisplayMode.RELATIVE,
    t_epoch: float = 0.0,
) -> float | None:
    """Parse ``HH:MM:SS.fff [UTC]``, ``MM:SS``, or seconds into master-clock seconds."""
    cleaned = text.strip()
    if not cleaned:
        return None
    has_utc = cleaned.lower().endswith("utc")
    if has_utc:
        cleaned = cleaned[:-3].strip()
    if not cleaned:
        return None
    if ":" not in cleaned:
        try:
            raw_val = float(cleaned)
        except ValueError:
            return None
        if (has_utc or mode != TimeDisplayMode.RELATIVE) and t_epoch > 0.0 and raw_val >= 1e8:
            return raw_val - t_epoch
        return raw_val

    sign = -1.0 if cleaned.startswith("-") else 1.0
    unsigned = cleaned[1:].strip() if cleaned[0] in "+-" else cleaned
    parts = unsigned.split(":")
    try:
        if len(parts) == 2:
            m_val, s_val = int(parts[0]), float(parts[1])
            if m_val < 0 or s_val < 0.0:
                return None
            return sign * (m_val * 60.0 + s_val)
        if len(parts) == 3:
            h_val, m_val, s_val = int(parts[0]), int(parts[1]), float(parts[2])
            if h_val < 0 or m_val < 0 or s_val < 0.0:
                return None
            if sign > 0 and t_epoch > 0.0 and (has_utc or mode != TimeDisplayMode.RELATIVE):
                use_utc = has_utc or mode == TimeDisplayMode.UTC
                wall = _wall_clock_to_master(h_val, m_val, s_val, t_epoch, use_utc=use_utc)
                if wall is not None:
                    return wall
            return sign * (h_val * 3600.0 + m_val * 60.0 + s_val)
    except (TypeError, ValueError):
        return None
    return None
