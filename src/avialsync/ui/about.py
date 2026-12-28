"""Help destinations and a bug-reportable About box.

The Help menu was Shortcuts, Diagnostics, About — a dead end. There was no way
to reach the documentation, the tutorial, the issue tracker, or a release, from
inside the application that those things describe.

About was three lines of prose with no version in them, which meant every bug
report arrived without one. It now carries the version, the commit, and every
library whose behaviour differs between releases, with one button to copy the
lot.

Every URL is read from the installed package metadata rather than written here.
They were repointed during the 0.1.6 cycle; hardcoded copies would have gone
stale silently, and this is the module that would have held them.
"""

from __future__ import annotations

import platform
import sys
from importlib import metadata

from avialsync import __version__

__all__ = ["docs_url", "project_urls", "version_report", "citation_text"]

#: Fallbacks used only when the package metadata is unavailable — a source tree
#: run without an install. Never the primary source.
_FALLBACK_URLS = {
    "Homepage": "https://github.com/anzalks/avialsync",
    "Documentation": "https://avialsync.readthedocs.io/",
    "Source": "https://github.com/anzalks/avialsync",
    "Issues": "https://github.com/anzalks/avialsync/issues",
    "Changelog": "https://github.com/anzalks/avialsync/releases",
}


def project_urls() -> dict[str, str]:
    """Return the project's declared URLs, from the installed metadata."""
    urls: dict[str, str] = {}
    try:
        raw = metadata.metadata("avialsync").get_all("Project-URL") or []
    except metadata.PackageNotFoundError:
        return dict(_FALLBACK_URLS)

    for entry in raw:
        label, _, url = str(entry).partition(",")
        if url:
            urls[label.strip()] = url.strip()
    return urls or dict(_FALLBACK_URLS)


def docs_url(page: str) -> str:
    """The published user guide's *page* (``"tutorials/first-session.html"``).

    Built on the declared ``Documentation`` URL, so the only address written
    down is the one in ``[project.urls]``.
    """
    base = project_urls().get("Documentation") or _FALLBACK_URLS["Documentation"]
    return f"{base.rstrip('/')}/en/latest/{page.lstrip('/')}"


def _library_version(module_name: str, attribute: str = "__version__") -> str:
    """Version of an installed library, or a marker rather than an exception."""
    try:
        module = __import__(module_name)
        return str(getattr(module, attribute, "") or metadata.version(module_name))
    except Exception:
        return "not installed"


def version_report() -> str:
    """A copyable block naming everything a bug report needs.

    Includes the libraries whose behaviour genuinely differs between releases —
    PyAV carries its own FFmpeg, Qt's version decides widget behaviour, numpy
    and polars decide parsing. A report without these costs a round trip.
    """
    lines = [
        f"AvialSync {__version__}",
        f"Python {sys.version.split()[0]}",
        f"Platform {platform.platform()}",
        f"PySide6 {_library_version('PySide6')}",
        f"PyAV {_library_version('av')}",
        f"numpy {_library_version('numpy')}",
        f"polars {_library_version('polars')}",
        f"pyqtgraph {_library_version('pyqtgraph')}",
    ]
    return "\n".join(lines)


def _parse_cff_fields(raw_cff: str) -> tuple[str, str, str, list[tuple[str, str, str]]]:
    """Extract ``(title, version, url, [(family, given, orcid), ...])`` from CITATION.cff."""
    title = "AvialSync"
    version = __version__
    url = _FALLBACK_URLS["Homepage"]
    authors: list[tuple[str, str, str]] = []
    cur_family = ""
    cur_given = ""
    cur_orcid = ""
    in_authors = False

    def _flush_author() -> None:
        nonlocal cur_family, cur_given, cur_orcid
        if cur_family or cur_given:
            authors.append((cur_family, cur_given, cur_orcid))
        cur_family = ""
        cur_given = ""
        cur_orcid = ""

    for raw_line in raw_cff.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not raw_line.startswith(" "):
            if in_authors:
                _flush_author()
                in_authors = False
            key, _, val = stripped.partition(":")
            clean = val.strip().strip('"').strip("'")
            if key == "authors":
                in_authors = True
            elif key == "title" and clean:
                title = clean
            elif key == "version" and clean:
                version = clean
            elif key == "url" and clean:
                url = clean
            continue
        if in_authors:
            if stripped.startswith("- "):
                _flush_author()
                stripped = stripped[2:].strip()
            key, _, val = stripped.partition(":")
            clean = val.strip().strip('"').strip("'")
            if key == "family-names":
                cur_family = clean
            elif key == "given-names":
                cur_given = clean
            elif key == "orcid":
                cur_orcid = clean
    if in_authors:
        _flush_author()
    return title, version, url, authors


def _format_citation_sections(raw_cff: str) -> str:
    """Format plain-text citation, BibTeX entry, and the canonical CITATION.cff source."""
    title, version, url, authors = _parse_cff_fields(raw_cff)
    if authors:
        plain_authors = "; ".join(
            f"{family}, {given}".strip(", ") for family, given, _orcid in authors
        )
        bib_authors = " and ".join(
            f"{family}, {given}".strip(", ") for family, given, _orcid in authors
        )
        first_slug = "".join(ch.lower() for ch in authors[0][0] if ch.isalnum()) or "avialsync"
        cite_key = f"{first_slug}_avialsync"
    else:
        plain_authors = "AvialSync contributors"
        bib_authors = "AvialSync contributors"
        cite_key = "avialsync"

    plain = f"{plain_authors}. {title} (v{version}). {url}"
    bibtex = "\n".join(
        [
            f"@software{{{cite_key},",
            f"  author  = {{{bib_authors}}},",
            f"  title   = {{{title}}},",
            f"  version = {{{version}}},",
            f"  url     = {{{url}}}",
            "}",
        ]
    )
    return "\n\n".join(
        [
            f"Plain-text citation\n{'-' * 19}\n{plain}",
            f"BibTeX\n{'-' * 6}\n{bibtex}",
            f"CITATION.cff\n{'-' * 12}\n{raw_cff.strip()}",
        ]
    )


def citation_text() -> str:
    """The citation the release process maintains, rendered as plain text, BibTeX, and CFF."""
    from pathlib import Path

    # The wheel and the frozen bundle ship it in resources/; a source checkout
    # (including an editable install) has only the repository-root copy.
    for candidate in (
        Path(__file__).resolve().parents[1] / "resources" / "CITATION.cff",
        Path(__file__).resolve().parents[3] / "CITATION.cff",
        Path(getattr(sys, "_MEIPASS", "")) / "avialsync" / "resources" / "CITATION.cff",
    ):
        try:
            if candidate.is_file():
                return _format_citation_sections(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return (
        "CITATION.cff was not found beside this installation.\n"
        "The canonical copy is in the repository."
    )
