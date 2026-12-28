"""Tests for published-package compatibility metadata."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path


def test_package_caps_python_at_3_12() -> None:
    """Published metadata supports exactly the tested Python range."""
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    metadata = tomllib.loads(pyproject.read_text(encoding="utf-8"))

    assert metadata["project"]["requires-python"] == ">=3.11,<3.13"


def _declared_version() -> str:
    """The version in pyproject.toml, which every other authority follows."""
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    return str(tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"])


def test_every_version_authority_agrees() -> None:
    """Four files declare the version, and a release is only safe if all four match.

    ``tools/prepare_release.py`` updates all four, and until now nothing checked
    that it had. Only the conda recipe was pinned to the package
    (``test_conda_recipe.py``); ``__version__`` and ``CITATION.cff`` were not
    pinned to anything.

    ``__version__`` is the one that could ship wrong. ``packaging/avialsync.spec``
    reads it to stamp the frozen bundle and the macOS
    ``CFBundleShortVersionString``, and the release workflow's
    ``verify_release_ref`` compares the *tag* against ``pyproject.toml`` only.
    So a stale ``__version__`` produces a tag, a wheel and a PyPI release that
    all agree on 0.1.8 while the installer reports 0.1.7 -- with every existing
    gate green.

    Hand-editing one file is the obvious way in; a half-applied
    ``prepare_release.py`` run is the other, since it rewrites the four in
    sequence and a failure between them leaves exactly this state.
    """
    root = Path(__file__).parents[1]
    declared = _declared_version()

    module = (root / "src/avialsync/__init__.py").read_text(encoding="utf-8")
    module_version = re.search(r'^__version__ = "([^"]+)"', module, re.MULTILINE)
    assert module_version is not None, "src/avialsync/__init__.py declares no __version__"
    assert module_version.group(1) == declared, (
        f"__version__ is {module_version.group(1)}, pyproject.toml says {declared}; "
        "the frozen bundle would report the wrong version"
    )

    citation = (root / "CITATION.cff").read_text(encoding="utf-8")
    citation_version = re.search(r'^version: "([^"]+)"', citation, re.MULTILINE)
    assert citation_version is not None, "CITATION.cff declares no version"
    assert citation_version.group(1) == declared, (
        f"CITATION.cff is {citation_version.group(1)}, pyproject.toml says {declared}"
    )


def test_the_release_helper_updates_every_authority() -> None:
    """The guard above is only as good as the tool it guards.

    A fifth version authority added later would be caught by nothing: the test
    above enumerates the files it knows about, so it cannot notice one it was
    never told about. This pins the other direction -- the release helper must
    touch each file the guard checks -- so adding an authority without teaching
    the helper fails here.
    """
    helper = (Path(__file__).parents[1] / "tools/prepare_release.py").read_text(encoding="utf-8")

    for authority in ("pyproject.toml", "src/avialsync/__init__.py", "CITATION.cff"):
        assert authority in helper, f"prepare_release.py never updates {authority}"
    assert "packaging/conda/meta.yaml" in helper, "prepare_release.py never updates the recipe"


def test_readthedocs_builds_the_same_supported_docs_environment() -> None:
    """Hosted documentation must build what the release workflow verifies."""
    root = Path(__file__).parents[1]
    configuration = (root / ".readthedocs.yaml").read_text(encoding="utf-8")
    docs_config = (root / "docs/conf.py").read_text(encoding="utf-8")

    assert "os: ubuntu-24.04" in configuration
    assert 'python: "3.12"' in configuration
    import yaml

    install = yaml.safe_load(configuration)["build"]["jobs"]["install"]
    assert any('".[docs]"' in command for command in install)
    assert all("--constraint requirements/ci-py3.12.txt" in command for command in install)
    assert "--build-constraint requirements/ci-py3.12.txt" in install[-1]
    # Metadata can be stale in an editable install. Documentation identifies
    # the running code; the release gate separately checks package agreement.
    import runpy

    from avialsync import __version__

    assert runpy.run_path(str(root / "docs/conf.py"))["release"] == __version__
    assert 'html_title = f"AvialSync {release}"' in docs_config


def test_distributions_ship_the_package_and_its_citation_only() -> None:
    """The sdist carries no repository tooling, and installs carry the citation.

    Without an sdist allowlist hatch packed every tracked file: agent notes, CI,
    tests and example data, 17 MB of it. And Help > About read CITATION.cff from
    the repository root, which no wheel, installer or bundle contains.
    """
    root = Path(__file__).parents[1]
    hatch = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]
    targets = hatch["build"]["targets"]

    assert sorted(targets["sdist"]["include"]) == [
        "/CITATION.cff",
        "/LICENSE",
        "/README.md",
        "/src/avialsync",
    ]
    assert targets["wheel"]["force-include"] == {"CITATION.cff": "avialsync/resources/CITATION.cff"}
    spec = (root / "packaging" / "avialsync.spec").read_text(encoding="utf-8")
    assert '(str(project_root / "CITATION.cff"), "avialsync/resources")' in spec
    assert "copy_metadata('avialsync')" in spec
    assert "'fsspec.implementations.http'" in spec
    assert "'aiohttp'" in spec
    assert "collect_data_files('tzdata')" in spec


def test_pyproject_entry_points_cover_every_builtin_loader_and_session_scanner() -> None:
    """Every built-in loader, session scanner, and analyzer must be declared as an entry point."""
    from avialsync.core.registry import _BUILTIN_ANALYZERS, _BUILTIN_LOADERS, _BUILTIN_SESSIONS

    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    entry_points = project["entry-points"]

    declared_loaders = set(entry_points["avialsync.loaders"].values())
    expected_loaders = {f"{mod}:{cls}" for mod, cls in _BUILTIN_LOADERS}
    assert expected_loaders <= declared_loaders

    declared_sessions = set(entry_points["avialsync.sessions"].values())
    expected_sessions = {f"{mod}:{cls}" for mod, cls in _BUILTIN_SESSIONS}
    assert expected_sessions <= declared_sessions

    declared_analyzers = set(entry_points["avialsync.analyzers"].values())
    expected_analyzers = {f"{mod}:{cls}" for mod, cls in _BUILTIN_ANALYZERS}
    assert expected_analyzers <= declared_analyzers


def test_about_fallback_urls_cover_every_declared_project_url() -> None:
    """Frozen builds without dist-info fallbacks must still resolve every Help URL."""
    from avialsync.ui.about import _FALLBACK_URLS

    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert set(project["urls"]) <= set(_FALLBACK_URLS)


def test_pypi_author_metadata_names_sole_package_author() -> None:
    """Keep one email-bearing PEP 621 author so PyPI Credits displays Anzal K Shahul."""
    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["authors"] == [{"name": "Anzal K Shahul", "email": "anzal.ks@gmail.com"}]
