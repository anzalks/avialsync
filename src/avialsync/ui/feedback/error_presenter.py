"""Errors are presented, never dumped.

Every failure used to reach the user the same way: ``f"Could not do X:\\n{e}"``
in a bare ``QMessageBox`` with an OK button.  That is an exception string in a
box.  It tells someone that something failed, in the vocabulary of the code that
failed, and offers nothing to do about it, and the code did it in forty
places.

A presented error has three parts and this module is where they are decided:

**A title** naming what the user was doing, not what the code was doing.
**A cause** in plain language — what happened, and what it means for their data.
**Named recovery actions** — Locate file…, Retry, Open log, Copy diagnostics —
so the dialog is somewhere to act rather than somewhere to click OK.

The raw exception is kept, behind *Show details*.  It is what a bug report
needs and what a scientist reading a dialog does not.

Presentation is non-modal by default: the strip reports it and the
session stays reachable behind it.  A modal is used only when the user must
choose between recovery actions before anything else can sensibly happen.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

from avialsync.core.errors import (
    AvialSyncError,
    CacheError,
    CalibrationError,
    CodecUnsupportedError,
    ExportError,
    FileUnreadableError,
    LoaderContractError,
    MissingColumnError,
    NonMonotonicTimeError,
    SourceOpenError,
    SyncAmbiguityError,
    SyncEvidenceError,
    WheelFitError,
)
from avialsync.ui.i18n import tr

__all__ = ["Recovery", "PresentedError", "present", "presentation_for"]


@dataclasses.dataclass(frozen=True)
class Recovery:
    """One named thing the user can do about a failure."""

    #: Stable id, so a caller can offer only the actions it can actually honour.
    action_id: str
    label: str


#: The standard actions. A presenter names them; the caller wires the ones it
#: can perform and drops the rest, rather than offering a button that does
#: nothing.
LOCATE = Recovery("locate", tr("Locate file…"))
RETRY = Recovery("retry", tr("Retry"))
OPEN_LOG = Recovery("open_log", tr("Open log"))
COPY_DIAGNOSTICS = Recovery("copy_diagnostics", tr("Copy diagnostics"))
CHOOSE_COLUMN = Recovery("choose_column", tr("Choose a column…"))
REIMPORT = Recovery("reimport", tr("Re-import with different settings…"))


def _translate_recoveries(recoveries: tuple[Recovery, ...]) -> tuple[Recovery, ...]:
    """Re-translate recovery labels dynamically against the active catalogue."""
    return tuple(Recovery(item.action_id, tr(item.label)) for item in recoveries)


@dataclasses.dataclass(frozen=True)
class PresentedError:
    """A failure, in the user's terms."""

    title: str
    cause: str
    recoveries: tuple[Recovery, ...] = ()
    details: str = ""
    #: Whether the session can carry on without a decision. Almost always True:
    #: partial success beats refusal, and the application informs rather
    #: than blocks.
    recoverable: bool = True


#: What each typed exception means, and what to do about it.
#:
#: Keyed by class rather than matched on message text: a message is prose that
#: changes, a type is a contract. Every exception type in `core/errors.py` has
#: an entry here rather than silently falling back to its own repr.
_PRESENTERS: dict[type[BaseException], Callable[[BaseException], PresentedError]] = {}


def _register(
    exc_type: type[BaseException],
) -> Callable[
    [Callable[[BaseException], PresentedError]], Callable[[BaseException], PresentedError]
]:
    def decorate(
        builder: Callable[[BaseException], PresentedError],
    ) -> Callable[[BaseException], PresentedError]:
        _PRESENTERS[exc_type] = builder
        return builder

    return decorate


@_register(SourceOpenError)
def _source_open(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("That file could not be opened"),
        cause=tr(
            "The file may have moved, be on a disconnected drive, or be in a format "
            "AvialSync has no loader for. Everything else in the session is unaffected."
        ),
        recoveries=_translate_recoveries((LOCATE, RETRY, COPY_DIAGNOSTICS)),
        details=str(error),
    )


@_register(FileUnreadableError)
def _unreadable(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("That file could not be read"),
        cause=tr(
            "The file was found but could not be parsed. It may be truncated, still "
            "being written by the acquisition system, or not the format it looks like."
        ),
        recoveries=_translate_recoveries((LOCATE, RETRY, COPY_DIAGNOSTICS)),
        details=str(error),
    )


@_register(CodecUnsupportedError)
def _codec(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("That video uses a codec AvialSync cannot decode"),
        cause=tr(
            "The container opened but its video stream is in an unsupported format. "
            "Generating a proxy converts it to something playable without touching "
            "the original recording."
        ),
        recoveries=_translate_recoveries((COPY_DIAGNOSTICS,)),
        details=str(error),
    )


@_register(MissingColumnError)
def _missing_column(error: BaseException) -> PresentedError:
    available = getattr(error, "available", [])
    column = getattr(error, "column", "")
    listed = ", ".join(available[:12]) or tr("none")
    return PresentedError(
        title=tr("No column named {column!r}").format(column=column),
        cause=tr("The file was read, but that column is not in it. It has: {listed}.").format(
            listed=listed
        ),
        recoveries=_translate_recoveries((CHOOSE_COLUMN, REIMPORT)),
        details=str(error),
    )


@_register(NonMonotonicTimeError)
def _non_monotonic(error: BaseException) -> PresentedError:
    row = getattr(error, "row", None)
    if row is not None:
        cause = tr(
            "Time steps backwards at row {row}, so samples cannot be placed on the master "
            "clock in order. This usually means a wrapped counter, a concatenated "
            "recording, or the wrong column chosen as time."
        ).format(row=row)
    else:
        cause = tr(
            "Time steps backwards, so samples cannot be placed on the master "
            "clock in order. This usually means a wrapped counter, a concatenated "
            "recording, or the wrong column chosen as time."
        )
    return PresentedError(
        title=tr("Timestamps go backwards in that file"),
        cause=cause,
        recoveries=_translate_recoveries((REIMPORT, COPY_DIAGNOSTICS)),
        details=str(error),
    )


@_register(CacheError)
def _cache(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("The import cache could not be used"),
        cause=tr(
            "The parsed copy in AvialSync's cache folder could not be read or written. "
            "Your recording is untouched — cache writes are atomic, so the previous "
            "cache is still valid. Check free space and the cache folder's permissions."
        ),
        recoveries=_translate_recoveries((RETRY, OPEN_LOG, COPY_DIAGNOSTICS)),
        details=str(error),
    )


@_register(LoaderContractError)
def _loader_contract(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("A format plugin returned data AvialSync cannot use"),
        cause=tr(
            "The file is readable; the plugin that read it returned chunks that do "
            "not line up. This is a defect in the plugin rather than in your data, "
            "so the diagnostics are worth sending to whoever maintains it."
        ),
        recoveries=_translate_recoveries((COPY_DIAGNOSTICS, OPEN_LOG)),
        details=str(error),
    )


@_register(SyncAmbiguityError)
def _sync_ambiguous(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("The alignment evidence fits more than one answer"),
        cause=tr(
            "Several offsets match the events equally well, so accepting one would "
            "be a guess. Nothing has been changed. Narrow the evidence — a longer "
            "span, or a channel with a less regular pattern — and try again."
        ),
        recoveries=_translate_recoveries((RETRY,)),
        details=str(error),
    )


@_register(SyncEvidenceError)
def _sync_evidence(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("There is not enough evidence to align these sources"),
        cause=tr(
            "Too few events matched to fit an offset worth trusting. Nothing has "
            "been changed. A manual offset is available if the recordings have no "
            "shared events to match."
        ),
        recoveries=_translate_recoveries((RETRY,)),
        details=str(error),
    )


@_register(ExportError)
def _export(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("That export was not written"),
        cause=tr(
            "The file you asked for could not be produced. Nothing in the open "
            "session changed, and no recording was touched — check free space, "
            "folder permissions, and that the destination is still reachable."
        ),
        recoveries=_translate_recoveries((RETRY, OPEN_LOG, COPY_DIAGNOSTICS)),
        details=str(error),
    )


@_register(CalibrationError)
def _calibration(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("The camera calibration could not be used"),
        cause=tr(
            "Nothing places these cameras in one 3D frame, so points clicked in "
            "each view cannot be combined. Your recordings are unchanged. Point at "
            "the rig's calibration.toml, or fit one from this session's tracking."
        ),
        recoveries=_translate_recoveries((RETRY, COPY_DIAGNOSTICS)),
        details=str(error),
    )


@_register(WheelFitError)
def _wheel_fit(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("The clicked bars do not determine a wheel"),
        cause=tr(
            "No wheel was added and nothing was changed. Click both ends of two or "
            "three neighbouring bars, each in at least two cameras, and check the "
            "bar count."
        ),
        recoveries=_translate_recoveries((RETRY,)),
        details=str(error),
    )


@_register(AvialSyncError)
def _generic(error: BaseException) -> PresentedError:
    return PresentedError(
        title=tr("That did not work"),
        cause=tr(
            "The operation failed and was stopped. Your recordings and the open "
            "session are unchanged."
        ),
        recoveries=_translate_recoveries((RETRY, COPY_DIAGNOSTICS)),
        details=str(error),
    )


def presentation_for(error: BaseException) -> PresentedError:
    """Return the presentation for *error*, walking its class hierarchy.

    Walking the MRO rather than requiring an exact match means a new subclass
    of an already-handled type presents sensibly on the day it is added, and
    only the *base* types need an entry.
    """
    for klass in type(error).__mro__:
        builder = _PRESENTERS.get(klass)
        if builder is not None:
            return builder(error)
    return PresentedError(
        title=tr("Something went wrong"),
        cause=tr(
            "An unexpected error stopped the operation. Your recordings and the "
            "open session are unchanged."
        ),
        recoveries=_translate_recoveries((COPY_DIAGNOSTICS, OPEN_LOG)),
        details=f"{type(error).__name__}: {error}",
    )


def present(error: BaseException, *, doing: str = "") -> PresentedError:
    """Presentation for *error*, optionally naming what the user was doing.

    *doing* replaces the generic title with the user's own framing — "Could not
    open cam2.mp4" says more than "That file could not be opened" — while the
    cause and the recoveries stay the ones the error type earned.
    """
    presented = presentation_for(error)
    if not doing:
        return presented
    return dataclasses.replace(presented, title=doing)
