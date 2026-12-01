"""Tests for artifact kind definitions and session schema parity."""

from __future__ import annotations

from pathlib import Path

import pytest

from avialsync.core.artifact_provenance import record
from avialsync.core.artifacts import KINDS, SESSION_SCHEMA_VERSION, get_kind
from avialsync.core.session import SessionState


def test_session_artifact_schema_matches_session_state_version() -> None:
    """The session artifact kind and provenance must agree with SessionState's schema."""
    current_version = SessionState().to_dict()["version"]

    assert SESSION_SCHEMA_VERSION == current_version
    assert get_kind("session").schema == f"avialsync-session/{current_version}"
    assert record("session")["format"] == f"avialsync-session/{current_version}"


def test_artifact_kind_lookup_and_sidecar_targets(tmp_path: Path) -> None:
    """Every ``ArtifactKind.target_for`` and ``get_kind`` branch stays exercised."""
    session_kind = get_kind("session")
    assert get_kind(session_kind) is session_kind
    with pytest.raises(ValueError, match="user-selected destination"):
        session_kind.target_for(tmp_path / "trial.avv")

    pose = tmp_path / "FaceCam_eks.csv"
    assert get_kind("pointfix").target_for(pose) == tmp_path / "FaceCam_eks_csv_avialfix.csv"
    assert (
        get_kind("custom-markers-2d").target_for(pose)
        == tmp_path / "FaceCam_eks_custom_markers.csv"
    )
    assert {"reprojected-pose", "prop-tracking-3d", "prop-tracking-2d"} <= set(KINDS)
