"""Unit tests for sidecar path flattening across real and multi-segment virtual paths."""

from __future__ import annotations

from pathlib import Path

from avialsync.core.sidecar_names import beside, flat_name, on_disk


def test_flat_name_replaces_all_dots() -> None:
    assert flat_name("pose.v1.csv") == "pose_v1_csv"
    assert flat_name(Path("/rig/session.nwb")) == "session_nwb"


def test_on_disk_and_beside_for_plain_and_virtual_paths(tmp_path: Path) -> None:
    plain = tmp_path / "pose.csv"
    plain.write_text("t,v\n0,1\n", encoding="utf-8")
    assert on_disk(plain) == plain
    assert beside(plain, "_avialfix.csv") == tmp_path / "pose_csv_avialfix.csv"

    # Single-segment virtual stream inside an existing video container
    avi = tmp_path / "cam.avi"
    avi.write_bytes(b"00")
    joined = avi / "joined_parts"
    assert on_disk(joined) == tmp_path / "cam_avi_joined_parts"
    assert beside(joined, "_avialswap.csv") == tmp_path / "cam_avi_joined_parts_avialswap.csv"

    # Multi-segment virtual NWB path (ancestor > 1 level up is a file on disk)
    nwb = tmp_path / "sub-01.nwb"
    nwb.write_bytes(b"NWB")
    virtual_deep = nwb / "processing" / "behavior.v2" / "FaceCam"
    assert on_disk(virtual_deep) == tmp_path / "sub-01_nwb_processing_behavior_v2_FaceCam"
    assert (
        beside(virtual_deep, "_avialfix.csv")
        == tmp_path / "sub-01_nwb_processing_behavior_v2_FaceCam_avialfix.csv"
    )
