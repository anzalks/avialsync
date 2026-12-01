"""Tests for the installed ``avialsync --version`` CLI option."""

from __future__ import annotations

import sys

import pytest

from avialsync import __version__
from avialsync.__main__ import _parse_args, main


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_parse_args_prints_version_and_exits_zero(
    flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both ``--version`` and ``-V`` print the running package version and exit 0."""
    with pytest.raises(SystemExit) as exc_info:
        _parse_args([flag])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out == f"avialsync {__version__}\n"


def test_main_version_exits_before_starting_qt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``avialsync --version`` runs headlessly without constructing a QApplication."""
    monkeypatch.setattr(sys, "argv", ["avialsync", "--version"])

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 0
    assert capsys.readouterr().out == f"avialsync {__version__}\n"
