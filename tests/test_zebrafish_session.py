"""Headless unit and contract tests for zebrafish behavior and 2P session loaders."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import av
import h5py
import numpy as np
import pytest

from avialsync.core.cache import CacheManager
from avialsync.core.plugin_check import check_path
from avialsync.core.registry import LoaderRegistry
from avialsync.loaders.csv_loader import CSVLoader
from avialsync.loaders.zebrafish_imaging import ZebrafishImagingSource
from avialsync.loaders.zebrafish_pose import ZebrafishPoseSource
from avialsync.loaders.zebrafish_roi import ZebrafishROISource
from avialsync.loaders.zebrafish_session import ZebrafishSessionSource
from avialsync.loaders.zebrafish_tracking import ZebrafishBehaviorSource
from avialsync.loaders.zebrafish_video import ZebrafishVideoSource
from avialsync.ui.roi_linking import extract_roi_token


def write_synthetic_mp4(
    path: Path, width: int, height: int, frame_count: int, nominal_fps: int
) -> None:
    """Encode a deterministic synthetic MP4 setting both stream and codec time_base."""
    tb = Fraction(1, nominal_fps)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=nominal_fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        stream.time_base = tb
        stream.codec_context.time_base = tb
        for idx in range(frame_count):
            img = np.full((height, width, 3), (idx * 7) % 255, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(img, format="rgb24")
            frame.pts = idx
            frame.time_base = tb
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def build_2025_freely_swimming_dir(parent: Path) -> Path:
    """Create a 2025-style freely-swimming folder (timestamps in main HDF5 + pandas bouts)."""
    exp_dir = parent / "2025-12-07_13-36-05_setup4_arena2"
    exp_dir.mkdir(parents=True)
    n_frames = 24
    t0 = 1_765_110_965.5
    ts = t0 + np.arange(n_frames, dtype=np.float64) / 60.0

    write_synthetic_mp4(
        exp_dir / "repeat00_raw_data_freely_swimming_full_movie.mp4", 128, 128, n_frames, 60
    )
    write_synthetic_mp4(exp_dir / "repeat00_background_movie.mp4", 128, 128, 4, 1)
    (exp_dir / "experiment_information.txt").write_text(
        "experiment_ID:\texp_2025\nsetup_index:\t4\narena_index:\t2\n"
        "fish_genotype:\tWT\nfish_age:\t6\nstimulus_information_stimulus_script:\tgray.py\n",
        encoding="utf-8",
    )
    (exp_dir / "gray.py").write_text("# Panda3D gray stimulus\n", encoding="utf-8")

    cols = [
        "time",
        "fish_contour_area",
        "x_position",
        "y_position",
        "accumulated_path",
        "accumulated_orientation",
        "posture_midline_curvature",
        "posture_midline_length",
        *[f"midline_x{i:02d}" for i in range(10)],
        *[f"midline_y{i:02d}" for i in range(10)],
    ]
    h5_path = exp_dir / f"{exp_dir.name}.hdf5"
    with h5py.File(h5_path, "w") as h5:
        h5.attrs["setup_index"] = 4
        h5.attrs["arena_index"] = 2
        h5.attrs["experiment_ID"] = "exp_2025"
        rep = h5.create_group("repeat00")
        raw = rep.create_group("raw_data")
        raw.create_dataset("freely_swimming_full_movie_timestamps", data=ts)
        for fish_idx, fish_name in enumerate(("fish00", "fish01")):
            fgrp = raw.create_group(fish_name)
            mat = np.zeros((n_frames, len(cols)), dtype=np.float64)
            mat[:, 0] = ts
            mat[:, 1] = 120.0 + fish_idx * 10.0
            mat[:, 2] = 0.0 if fish_idx == 0 else 0.5
            mat[:, 3] = 0.0 if fish_idx == 0 else -0.5
            mat[:, 4] = np.linspace(0.0, 1.0, n_frames)
            mat[:, 5] = 0.0  # 0 deg orientation -> +x is right
            mat[:, 6] = np.sin(np.linspace(0.0, 3.0, n_frames))
            mat[:, 7] = 0.1
            for k in range(10):
                mat[:, 8 + k] = (k - 5) * 0.01
                mat[:, 18 + k] = 0.0
            if fish_idx == 1:
                mat[0, 2:] = np.nan  # Undetected fish on first frame
            ds = fgrp.create_dataset("freely_swimming_tracking_data", data=mat)
            ds.attrs["column_names"] = np.asarray(cols, dtype="S")
        stim = raw.create_dataset(
            "stimulus_information",
            data=np.asarray([[t0 + 0.05, t0 + 0.25, 0.0]], dtype=np.float64),
        )
        stim.attrs["stimulus_index_names"] = np.asarray(["black"], dtype="S")
        bouts = rep.create_group("all_bout_data_pandas")
        bouts.create_dataset(
            "block0_items",
            data=np.asarray(["start_time", "end_time", "estimated_orientation_change"], dtype="S"),
        )
        bouts.create_dataset(
            "block0_values",
            data=np.asarray([[t0 + 0.1, t0 + 0.2, 25.0]], dtype=np.float64),
        )
    return exp_dir


def build_2026_freely_swimming_dir(parent: Path) -> Path:
    """Create a 2026-style folder (nominal 90 fps MP4 paired with 45 Hz sibling HDF5)."""
    exp_dir = parent / "2026-08-03_12-07-35_setup0_arena0"
    exp_dir.mkdir(parents=True)
    n_frames = 27
    t0 = 1_785_758_855.0
    ts = t0 + np.arange(n_frames, dtype=np.float64) / 45.0

    mp4 = exp_dir / "arena0_camera0_repeat00_raw_data_freely_swimming_full_movie.mp4"
    write_synthetic_mp4(mp4, 192, 192, n_frames, 90)  # Nominal 90 fps vs real 45 Hz!
    with h5py.File(mp4.with_suffix(".hdf5"), "w") as th5:
        th5.create_dataset("timestamps", data=ts)

    bg_mp4 = exp_dir / "arena0_camera0_repeat00_background_movie.mp4"
    write_synthetic_mp4(bg_mp4, 192, 192, 3, 1)
    with h5py.File(bg_mp4.with_suffix(".hdf5"), "w") as bgh5:
        bgh5.create_dataset("timestamps", data=np.asarray([t0, t0 + 0.25, t0 + 0.5]))

    (exp_dir / ".elabftw_experiment_ids.json").write_text(
        '{"id": 7496, "unique_id": "20260803-abc"}', encoding="utf-8"
    )
    cols = [
        "time",
        "fish_contour_area",
        "x_position",
        "y_position",
        "z_position",
        "accumulated_path",
        "accumulated_orientation",
        "posture_midline_curvature",
        *[f"midline_x{i:02d}" for i in range(10)],
        *[f"midline_y{i:02d}" for i in range(10)],
    ]
    with h5py.File(exp_dir / f"{exp_dir.name}.hdf5", "w") as h5:
        h5.attrs["setup_index"] = 0
        h5.attrs["arena_index"] = 0
        h5.attrs["experiment_ID"] = "exp_2026"
        rep = h5.create_group("repeat00")
        raw = rep.create_group("raw_data")
        fgrp = raw.create_group("fish00")
        mat = np.zeros((n_frames, len(cols)), dtype=np.float64)
        mat[:, 0] = ts
        mat[:, 1] = 150.0
        mat[:, 2] = 0.0  # Center of 192x192 -> (96, 96)
        mat[:, 3] = 0.0
        mat[:, 4] = 0.02
        mat[:, 6] = 90.0
        mat[:, 7] = 0.2
        ds = fgrp.create_dataset("freely_swimming_tracking_data", data=mat)
        ds.attrs["column_names"] = np.asarray(cols, dtype="S")
        stim = raw.create_dataset(
            "stimulus_information",
            data=np.asarray([[t0 + 0.1, t0 + 0.4, 1.0]], dtype=np.float64),
        )
        stim.attrs["stimulus_index_names"] = np.asarray(["grating_l", "grating_r"], dtype="S")
        interp = rep.create_group("interpolated_data").create_group("fish00")
        bds = interp.create_dataset(
            "bout_data",
            data=np.asarray([[t0 + 0.15, t0 + 0.25, -18.5]], dtype=np.float64),
        )
        bds.attrs["column_names"] = np.asarray(
            ["start_time", "end_time", "estimated_orientation_change"], dtype="S"
        )
    return exp_dir


def build_2p_imaging_dir(
    parent: Path, *, include_main_h5: bool = True, include_curated_csv: bool = True
) -> Path:
    """Create a 2P + tail-tracking + Cellpose folder where z001 ran before z000."""
    exp_dir = parent / "2026-11-17_15-05-41_fish019_setup0_arena0_MJ"
    exp_dir.mkdir(parents=True)
    # Static registration artifacts that must be ignored
    (exp_dir / "zstack_reg.tif").write_bytes(b"II*\x00")
    (exp_dir / "brain_atlas.nrrd").write_text("NRRD0004\n", encoding="utf-8")
    (exp_dir / "diagnostic.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    if include_curated_csv:
        # UTF-8 with BOM, matching torus_cells.csv
        (exp_dir / "torus_cells.csv").write_bytes(
            "\ufeffplane,cell_id,motor,visual\nz001,2,0,7\nz000,1,3,1\n".encode("utf-8")
        )

    t_z1 = 1_794_924_345.0 + np.arange(16, dtype=np.float64) * 0.5  # z001 FIRST
    t_z0 = 1_794_924_400.0 + np.arange(16, dtype=np.float64) * 0.5  # z000 SECOND
    plane_specs = [
        ("repeat00_tile000_z000_950nm", t_z0, 222.7),
        ("repeat00_tile000_z001_950nm", t_z1, 260.1),
    ]

    if include_main_h5:
        with h5py.File(exp_dir / f"{exp_dir.name}.hdf5", "w") as mh5:
            mh5.attrs["experiment_ID"] = "fish019_2p"
            mh5.attrs["setup_index"] = 0
            mh5.attrs["arena_index"] = 0
            for gname, ts, pos_z in plane_specs:
                grp = mh5.create_group(gname)
                mc = grp.create_group("mc_data/fish00").create_dataset(
                    "imaging_data_channel0",
                    data=np.full((len(ts), 24, 20), 500, dtype=np.uint16),
                )
                mc.attrs["position_z"] = pos_z
                mc.attrs["dx"] = 0.231
                mc.attrs["dx_dy_unit"] = "micron"
                raw_f = grp.create_group("raw_data/fish00")
                raw_img = raw_f.create_dataset(
                    "imaging_data_channel0",
                    data=np.full((len(ts), 24, 20), 400, dtype=np.uint16),
                )
                raw_img.attrs["position_z"] = pos_z
                raw_img.attrs["dx"] = 0.231
                raw_img.attrs["dx_dy_unit"] = "micron"
                info = np.column_stack((ts, np.zeros((len(ts), 2))))
                raw_f.create_dataset("imaging_information", data=info)
                tail_t = np.linspace(ts[0], ts[-1], 120)
                tail_mat = np.column_stack(
                    (tail_t, np.sin(tail_t) * 15.0, np.abs(np.cos(tail_t)) * 4.0)
                )
                tds = raw_f.create_dataset("tail_tracking_data", data=tail_mat)
                tds.attrs["column_names"] = np.asarray(
                    ["time", "tail_tip_deflection", "tail_tip_deflection_windowed_variance"],
                    dtype="S",
                )
                stim = grp["raw_data"].create_dataset(
                    "stimulus_information",
                    data=np.asarray([[ts[2], ts[6], 0.0], [ts[8], ts[12], 2.0]]),
                )
                stim.attrs["stimulus_index_names"] = np.asarray(
                    ["motion_rightward", "motion_leftward", "luminance_on", "luminance_off"],
                    dtype="S",
                )

    with h5py.File(exp_dir / f"{exp_dir.name}_preprocessed_data.h5", "w") as ph5:
        ph5.attrs["experiment_ID"] = "fish019_2p"
        ph5.attrs["stimulus"] = "looming_dots.py"
        for gname, ts, pos_z in plane_specs:
            grp = ph5.create_group(gname)
            pfish = grp.create_group("preprocessed_data/fish00")
            avg = pfish.create_dataset(
                "imaging_data_channel0_time_averaged",
                data=np.full((24, 20), 650, dtype=np.uint16),
            )
            avg.attrs["position_z"] = pos_z
            avg.attrs["dx"] = 0.231
            avg.attrs["dx_dy_unit"] = "micron"
            pfish.create_dataset("imaging_information", data=np.column_stack((ts, ts * 0.0)))
            stim = grp["preprocessed_data"].create_dataset(
                "stimulus_information",
                data=np.asarray([[ts[2], ts[6], 0.0], [ts[8], ts[12], 2.0]]),
            )
            stim.attrs["stimulus_index_names"] = np.asarray(
                ["motion_rightward", "motion_leftward", "luminance_on", "luminance_off"],
                dtype="S",
            )
            cp = pfish.create_group("cellpose_segmentation")
            masks = np.full((24, 20), 9999, dtype=np.uint16)
            unit_names = np.asarray([10000, 10001, 10002, 10003], dtype=np.uint16)
            contours_grp = cp.create_group("unit_contours")
            f_mat = np.zeros((4, len(ts)), dtype=np.float64)
            for idx, uid in enumerate(unit_names.tolist()):
                x0, y0 = 2 + idx * 4, 4 + idx * 3
                masks[y0 : y0 + 3, x0 : x0 + 3] = uid
                poly = np.asarray(
                    [[x0, y0], [x0 + 2, y0], [x0 + 2, y0 + 2], [x0, y0 + 2]], dtype=np.int32
                )
                contours_grp.create_dataset(str(uid), data=poly)
                f_mat[idx] = (idx + 1) * 100.0 + np.arange(len(ts), dtype=np.float64) * (idx + 1)
            cp.create_dataset("masks", data=masks)
            cp.create_dataset("unit_names", data=unit_names)
            cp.create_dataset("F", data=f_mat)
            tail_pd = grp.create_group("all_tail_data_pandas")
            tail_t_abs = np.linspace(ts[0], ts[-1], 60)
            tail_t_rel = tail_t_abs - tail_t_abs[0]
            tail_pd.create_dataset(
                "block0_items", data=np.asarray(["time", "tail_tip_deflection"], dtype="S")
            )
            tail_pd.create_dataset(
                "block0_values", data=np.column_stack((tail_t_rel, np.sin(tail_t_rel) * 12.0))
            )
            tail_pd.create_dataset("block1_items", data=np.asarray(["time_absolute"], dtype="S"))
            tail_pd.create_dataset(
                "block1_values", data=(tail_t_abs * 1e9).astype(np.int64).reshape(-1, 1)
            )
            bout_pd = grp.create_group("all_bout_data_pandas")
            bout_pd.create_dataset(
                "block0_items",
                data=np.asarray(
                    ["start_time", "end_time", "estimated_orientation_change"], dtype="S"
                ),
            )
            bout_pd.create_dataset(
                "block0_values",
                data=np.asarray([[ts[3] - ts[0], ts[4] - ts[0], 30.0]], dtype=np.float64),
            )
            bout_pd.create_dataset(
                "block1_items", data=np.asarray(["start_time_absolute"], dtype="S")
            )
            bout_pd.create_dataset(
                "block1_values", data=np.asarray([[int(ts[3] * 1e9)]], dtype=np.int64)
            )
            bout_pd.create_dataset(
                "block2_items", data=np.asarray(["end_time_absolute"], dtype="S")
            )
            bout_pd.create_dataset(
                "block2_values", data=np.asarray([[int(ts[4] * 1e9)]], dtype=np.int64)
            )
    return exp_dir


def test_single_2025_and_2026_sessions_pass_plugin_check_and_fix_mp4_fps(tmp_path: Path) -> None:
    registry = LoaderRegistry(plugin_dirs=[])
    dir_2025 = build_2025_freely_swimming_dir(tmp_path)
    dir_2026 = build_2026_freely_swimming_dir(tmp_path)

    rep_2025 = check_path(registry, dir_2025)
    assert rep_2025.ok, rep_2025.text()

    rep_2026 = check_path(registry, dir_2026)
    assert rep_2026.ok, rep_2026.text()

    # Standalone MP4 drop claims ZebrafishVideoSource (0.95 > 0.90) and fixes 90 fps -> 45 Hz
    mp4_2026 = dir_2026 / "arena0_camera0_repeat00_raw_data_freely_swimming_full_movie.mp4"
    assert registry.find_best_loader(mp4_2026) is ZebrafishVideoSource
    vloader = ZebrafishVideoSource()
    vloader.open(mp4_2026, {})
    mapping = vloader.exact_time_mapping()
    assert mapping is not None
    master, source = mapping
    assert len(master) == 27
    # Real recorded span is 26 / 45 s (~0.578 s), NOT container's 26 / 90 s (~0.289 s)
    assert np.isclose(master[-1] - master[0], 26.0 / 45.0, atol=1e-4)
    assert np.isclose(source[-1] - source[0], 26.0 / 90.0, atol=1e-3)


def test_parent_folder_joins_multi_trial_experiments_back_to_back_with_resolution_change(
    tmp_path: Path,
) -> None:
    collection = tmp_path / "Freely_swimming_fish"
    dir_2025 = build_2025_freely_swimming_dir(collection)
    dir_2026 = build_2026_freely_swimming_dir(collection)

    registry = LoaderRegistry(plugin_dirs=[])
    assert registry.find_best_session(collection) is ZebrafishSessionSource
    report = check_path(registry, collection)
    assert report.ok, report.text()

    layout = ZebrafishSessionSource().scan(collection, registry)
    assert len(layout.segments) == 2
    assert layout.segments[0][2] == dir_2025.name
    assert layout.segments[1][2] == dir_2026.name
    assert layout.segments[1][0] > layout.segments[0][1]

    # Primary video is joined into ONE VideoSource (plus 2 optional skipped background movies)
    primary_videos = [
        item
        for item in layout.items
        if item.loader is ZebrafishVideoSource and "_exclusive_group" not in item.config
    ]
    assert len(primary_videos) == 1
    v_item = primary_videos[0]
    v_src = ZebrafishVideoSource()
    v_src.open(v_item.path, dict(v_item.config))
    assert v_src.needs_conversion()
    manifest = v_src.prepare(lambda _p: None)
    assert manifest.is_file()
    exact = v_src.exact_time_mapping()
    assert exact is not None and len(exact[0]) == 24 + 27

    # Pose scales Trial 1 (128x128) center (0,0) -> (64,64) and Trial 2 (192x192) center -> (96,96)
    pose_item = next(item for item in layout.items if item.loader is ZebrafishPoseSource)
    pose_src = ZebrafishPoseSource()
    pose_src.open(pose_item.path, dict(pose_item.config))
    schema = pose_src.pose_schema()
    assert schema is not None and schema.individuals == ("fish00", "fish01")
    # Midpoint index 5 on 10-pt linspace of 0..9 has midline offset 0 when k=5 -> x_arena=0
    xs = np.concatenate([v for _t, v in pose_src.read_chunks("fish00_pt05_x")])
    ys = np.concatenate([v for _t, v in pose_src.read_chunks("fish00_pt05_y")])
    assert np.isclose(xs[0], 64.0, atol=1.0)
    assert np.isclose(ys[0], 64.0, atol=1.0)
    assert np.isclose(xs[-1], 96.0, atol=1.0)
    assert np.isclose(ys[-1], 96.0, atol=1.0)

    # Multi-folder drop via scan_together produces identical back-to-back layout
    together = ZebrafishSessionSource().scan_together([dir_2026, dir_2025], (), registry)
    assert together is not None
    t_layout, claimed = together
    assert set(claimed) == {dir_2025, dir_2026}
    assert len(t_layout.segments) == 2


def test_2p_imaging_cellpose_curated_csv_and_preprocessed_only_fallback(tmp_path: Path) -> None:
    registry = LoaderRegistry(plugin_dirs=[])
    exp_dir = build_2p_imaging_dir(
        tmp_path / "full", include_main_h5=True, include_curated_csv=True
    )

    # Curated ROI CSV must never be claimed as a time-series CSV
    assert CSVLoader.can_open(exp_dir / "torus_cells.csv") == 0.0

    report = check_path(registry, exp_dir)
    assert report.ok, report.text()

    layout = ZebrafishSessionSource().scan(exp_dir, registry)
    # Static .tif/.nrrd/.png ignored
    item_names = [item.path.name for item in layout.items]
    assert not any(name.endswith((".tif", ".nrrd", ".png")) for name in item_names)

    # Chronological order: z001 (recorded first) appears before z000
    assert len(layout.segments) == 2
    assert "z001" in layout.segments[0][2]
    assert "z000" in layout.segments[1][2]

    mc_items = [
        item
        for item in layout.items
        if item.loader is ZebrafishImagingSource and item.config.get("mode") == "mc_rois"
    ]
    assert len(mc_items) == 2
    img_src = ZebrafishImagingSource()
    meta = img_src.open(mc_items[0].path, dict(mc_items[0].config))
    try:
        assert meta.channel_count == 2
        assert meta.channel_names == ("2P Motion-Corrected", "Cellpose ROI F")
        assert "roi10002" in meta.roi_boxes
        assert "roi10002" in meta.roi_contours
        ch0 = img_src.read_frame(3, channel=0)
        ch1 = img_src.read_frame(3, channel=1)
        assert ch0.shape == (24, 20)
        assert int(ch0[0, 0]) == 500
        # Background (label 9999 at (0, 0)) is NaN; unit 10002 (idx=2 at x=10, y=10) has F[2, 3]
        assert np.isnan(ch1[0, 0])
        assert np.isclose(ch1[10, 10], 300.0 + 3 * 3.0)
    finally:
        img_src.close()

    # Curated torus_cells.csv selects unit 10000 + 2 = 10002 in z001 and attaches motor/visual
    roi_z1 = next(
        item
        for item in layout.items
        if item.loader is ZebrafishROISource and item.config.get("z_tag") == "z001"
    )
    roi_src = ZebrafishROISource()
    roi_src.open(roi_z1.path, dict(roi_z1.config))
    channels = roi_src.channels()
    shown = [c for c in channels if c.shown]
    assert [c.name for c in shown] == ["z1_roi10002"]
    assert "motor=0, visual=7" in shown[0].description
    assert extract_roi_token(shown[0].name) == "roi10002"

    # Preprocessed-only fallback (when large raw/mc .hdf5 is absent)
    pre_only_dir = build_2p_imaging_dir(
        tmp_path / "pre_only", include_main_h5=False, include_curated_csv=False
    )
    rep_pre = check_path(registry, pre_only_dir)
    assert rep_pre.ok, rep_pre.text()
    pre_layout = ZebrafishSessionSource().scan(pre_only_dir, registry)
    pre_mc = next(item for item in pre_layout.items if item.loader is ZebrafishImagingSource)
    pre_img = ZebrafishImagingSource()
    pre_meta = pre_img.open(pre_mc.path, dict(pre_mc.config))
    try:
        assert pre_meta.channel_names == ("2P Time-Averaged", "Cellpose ROI F")
        assert int(pre_img.read_frame(0, channel=0)[0, 0]) == 650
    finally:
        pre_img.close()
    beh_item = next(item for item in pre_layout.items if item.loader is ZebrafishBehaviorSource)
    beh_src = ZebrafishBehaviorSource()
    beh_src.open(beh_item.path, dict(beh_item.config))
    ch_names = {c.name for c in beh_src.channels()}
    assert {
        "tail_tip_deflection",
        "stimulus_index",
        "stim_luminance_on",
        "swim_bout_active",
    } <= ch_names
    # Preprocessed pandas datetime64[ns] timestamps rebase to >= 0.0 s (never -1.7e9)
    bout_t = np.concatenate([t for t, _v in beh_src.read_chunks("swim_bout_active")])
    tail_t = np.concatenate([t for t, _v in beh_src.read_chunks("tail_tip_deflection")])
    assert float(bout_t[0]) >= 0.0
    assert float(tail_t[0]) >= 0.0
    assert np.all(np.diff(bout_t) > 0.0)

    # Enclosed container paths produce distinct valid cache keys and reject missing containers
    cm = CacheManager(root=tmp_path / "cache_root")
    key_enclosed = cm.generate_key(roi_z1.path)
    assert str(roi_z1.path.name) in key_enclosed
    with pytest.raises(FileNotFoundError):
        cm.generate_key(tmp_path / "no_such_container.h5" / "cellpose_F")
