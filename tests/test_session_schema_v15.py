"""Unit tests for SessionState schema v15 serialization and defensive parsing branches."""

from __future__ import annotations

import pytest

from avialsync.core.session import SESSION_SCHEMA_VERSION, SessionState, VideoEntry


def test_session_schema_version_constant_and_roundtrip() -> None:
    assert SESSION_SCHEMA_VERSION == 15
    state = SessionState(
        videos=[VideoEntry(path="/rig/Front.mp4")],
        plot_view_mode="overlay",
        pinned_channels=[{"source_id": "srcA", "channel": "ch1"}],
        reprojection_markers={"/rig/Front.mp4": ["nose", "paw"]},
        prop_tracking={"Running wheel": {"export_3d": True, "features": ["centre"]}},
        stimulus_blinkers=[{"source_id": "daq.csv", "channel": "ttl_0"}],
    )
    encoded = state.to_dict()
    assert encoded["version"] == SESSION_SCHEMA_VERSION
    decoded = SessionState.from_dict(encoded)
    assert decoded.plot_view_mode == "overlay"
    assert decoded.pinned_channels == [{"source_id": "srcA", "channel": "ch1"}]
    assert decoded.reprojection_markers == {"/rig/Front.mp4": ["nose", "paw"]}
    assert decoded.prop_tracking == {"Running wheel": {"export_3d": True, "features": ["centre"]}}
    assert decoded.stimulus_blinkers == [{"source_id": "daq.csv", "channel": "ttl_0"}]


def test_session_from_dict_defensive_branches_and_invalid_version() -> None:
    with pytest.raises(ValueError, match="Unsupported session file version"):
        SessionState.from_dict({"version": SESSION_SCHEMA_VERSION + 1})

    with pytest.raises(ValueError, match="Unsupported session file version"):
        SessionState.from_dict({"version": 0})

    # Non-dict reprojection_markers & prop_tracking, invalid plot_view_mode, malformed pinned items
    fallback = SessionState.from_dict(
        {
            "version": 15,
            "plot_view_mode": "unknown_mode",
            "pinned_channels": ["not_a_dict", {"source_id": "s", "channel": ""}, {"channel": "ok"}],
            "reprojection_markers": ["invalid_list"],
            "prop_tracking": "invalid_str",
            "stimulus_blinkers": "not_a_list",
        }
    )
    assert fallback.plot_view_mode == "stacked"
    assert fallback.pinned_channels == [{"source_id": "", "channel": "ok"}]
    assert fallback.reprojection_markers == {}
    assert fallback.prop_tracking == {}
    assert fallback.stimulus_blinkers == []

    # Dicts containing empty keys, non-sequence/non-dict values, and blank marker names
    filtered = SessionState.from_dict(
        {
            "version": 15,
            "reprojection_markers": {
                "": ["nose"],
                "BadCam.mp4": "not_a_sequence",
                "TupleCam.mp4": ("", "tail"),
            },
            "prop_tracking": {
                "": {"export_3d": True},
                "BadProp": ["not_a_dict"],
                "GoodProp": {"export_2d": False},
            },
        }
    )
    assert filtered.reprojection_markers == {"TupleCam.mp4": ["tail"]}
    assert filtered.prop_tracking == {"GoodProp": {"export_2d": False}}
