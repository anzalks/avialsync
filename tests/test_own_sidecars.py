"""AvialSync's own sidecar files are never offered back as data to import.

Each is a well-formed CSV or TOML that a generic loader claims on extension
alone. The swap sidecar was missing from both filters -- its own docstring said
drop scanning and sniffing consulted it, and neither did -- so dropping a
folder with identity swaps offered ``pose.csv.avialswap.csv`` as a time series,
pre-selected, and the import then failed to parse it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from avialsync.core.registry import LoaderRegistry, is_own_sidecar
from avialsync.engine.drop_worker import DropScanWorker
from avialsync.loaders.tracking_loader import TrackingLoader

_ROWS = "frame,value\n1,2.0\n2,3.0\n"
_DLC_ROWS = (
    "scorer,DLC,DLC,DLC\nbodyparts,nose,nose,nose\ncoords,x,y,likelihood\n0,10.5,20.25,0.95\n"
)
SIDECARS = [
    "pose_csv_avialswap.csv",
    "pose_csv_avialfix.csv",
    "session_custom_markers.csv",
    "wheel_prop.toml",
]


@pytest.mark.parametrize("name", SIDECARS)
def test_no_loader_claims_one_of_our_sidecars(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    path.write_text(_ROWS, encoding="utf-8")

    assert is_own_sidecar(path)
    assert LoaderRegistry().find_best_loader(path) is None


def test_reprojected_pose_csv_is_directly_openable_yet_skipped_on_folder_scan(
    tmp_path: Path,
) -> None:
    reproj = tmp_path / "FaceCam_eks_reprojected.csv"
    reproj.write_text(_DLC_ROWS, encoding="utf-8")

    assert not is_own_sidecar(reproj)
    registry = LoaderRegistry()
    assert registry.find_best_loader(reproj) is TrackingLoader

    direct = DropScanWorker([reproj], registry)._collect_drop_candidates(reproj)
    assert [(p.name, cls) for p, cls, _cfg in direct] == [
        ("FaceCam_eks_reprojected.csv", TrackingLoader)
    ]


def test_a_folder_scan_offers_the_data_and_none_of_its_sidecars(tmp_path: Path) -> None:
    (tmp_path / "pose.csv").write_text(_ROWS, encoding="utf-8")
    (tmp_path / "FaceCam_eks_reprojected.csv").write_text(_DLC_ROWS, encoding="utf-8")
    for name in SIDECARS:
        (tmp_path / name).write_text(_ROWS, encoding="utf-8")
    registry = LoaderRegistry()

    offered = {
        path.name
        for path, _loader, _config in DropScanWorker([tmp_path], registry)._collect_drop_candidates(
            tmp_path
        )
    }

    assert "pose.csv" in offered
    assert "FaceCam_eks_reprojected.csv" not in offered
    assert offered.isdisjoint(SIDECARS)
