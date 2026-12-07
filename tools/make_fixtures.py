"""Synthetic ground-truth data generator for AvialSync fixtures.

This script creates video and time-series data with known properties for sync testing.
All videos have a binary frame-index strip encoded in the top row.
"""

import argparse
import json
import pathlib
import shutil
import subprocess
import sys

import numpy as np
import polars as pl

# Note: we need the framestrip encoder. Since it's in tests/, we should add it
# to path or duplicate. For simplicity, we can just duplicate the tiny encoder
# here, or import it if PYTHONPATH is set.
# Let's just duplicate the encoder logic here to keep tools/ isolated, or modify sys.path.
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from tests.util_framestrip import encode_frame_index


def generate_sync_ground_truth(out_path: pathlib.Path) -> None:
    """Write physical clock truth, known timing error, and misleading local PTS.

    Every array is a statement about clocks whose true relation is known:

    * ``master_events`` are the true instants, irregularly spaced (0.8-1.2 s).
    * ``reference_raw`` is the DAQ's record of them on a clock running 45 ppm
      fast from 2.0 s (TimeMap(2.0, 162.0)); ``target_raw`` is a second
      recorder 60 ppm fast from 3.0 s (TimeMap(3.0, 216.0)).
    * ``camera_pts`` is a camera's container clock for one exposure per event,
      counting from its own first frame and running 30 ppm fast.
    * ``target_jitter_small``/``_large`` add bounded uniform timing error of
      ``jitter_small_bound``/``jitter_large_bound`` seconds to ``target_raw``.
    * ``video_a_pts``/``video_b_pts`` are identical 30 fps grids from cameras
      whose true starts differ by 7.25 s -- the false exact alignment.
    * ``dropped_strobe``/``extra_strobe`` lose or gain one pulse at event 185.
    * ``sparse_*`` keep events 0-99 and 300-399, leaving a ~200 s gap.
    """
    rng = np.random.default_rng(20261008)
    master_events = np.cumsum(rng.uniform(0.8, 1.2, 400))
    reference_raw = master_events * (1.0 + 45e-6) + 2.0
    target_raw = master_events * (1.0 + 60e-6) + 3.0
    camera_pts = (master_events - master_events[0]) * (1.0 + 30e-6)
    jitter_small_bound = 0.0004
    jitter_large_bound = 0.003
    local_video_pts = np.arange(900, dtype=np.float64) / 30.0
    # Identical PTS grids with unrelated physical starts are the false exact
    # alignment this fixture must continue to expose.
    video_a_master_start = 10.0
    video_b_master_start = 17.25
    dropped = np.delete(master_events, 185)
    extra = np.sort(np.append(master_events, master_events[185] + 0.17))
    sparse_indices = np.r_[0:100, 300:400]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        master_events=master_events,
        reference_raw=reference_raw,
        target_raw=target_raw,
        camera_pts=camera_pts,
        target_jitter_small=target_raw + rng.uniform(-1.0, 1.0, 400) * jitter_small_bound,
        target_jitter_large=target_raw + rng.uniform(-1.0, 1.0, 400) * jitter_large_bound,
        jitter_small_bound=jitter_small_bound,
        jitter_large_bound=jitter_large_bound,
        video_a_pts=local_video_pts,
        video_b_pts=local_video_pts.copy(),
        video_a_master_start=video_a_master_start,
        video_b_master_start=video_b_master_start,
        dropped_strobe=dropped,
        extra_strobe=extra,
        sparse_reference=master_events[sparse_indices],
        sparse_target=target_raw[sparse_indices],
    )


def generate_video(
    out_path: pathlib.Path,
    fps: float,
    frames: int,
    variant: str = "base",
    offset: float = 0.0,
    drift_ms_per_hour: float = 0.0,
    width: int = 640,
    height: int = 360,
) -> None:
    """Generate a video using numpy and ffmpeg.

    Variants:
    - base: h264 8-bit short-GOP
    - high_10bit: h265 10-bit long-GOP
    - mono_12bit: h265 12-bit greyscale
    - vfr: variable frame rate (via remux)
    - dropped_frames: 30fps but drops every 97th frame
    - no_metadata: stripped metadata
    - image_seq: outputs to a folder of tiffs
    - split: 2-part split video
    """
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-s",
        f"{width}x{height}",
        "-pix_fmt",
        "gray",
        "-r",
        str(fps),
        "-i",
        "-",
    ]

    # Configure output formats based on variant
    if variant in ("base", "no_metadata", "split"):
        # h264 8-bit short-GOP (e.g. g=15 for 30fps = 0.5s)
        cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "15"])
    elif variant == "high_10bit":
        # h265 10-bit long-GOP (g=300)
        cmd.extend(
            ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-g", "300"]
        )
    elif variant == "mono_12bit":
        # h265 12-bit greyscale (using gray10le since gray12le is less common, or yuv420p12le)
        cmd.extend(
            ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "gray10le"]
        )  # FFmpeg x265 supports 10 or 12, we'll use 10 for safety if 12 isn't compiled.
    elif variant == "image_seq":
        out_path.mkdir(parents=True, exist_ok=True)
        out_path = out_path / "img_%06d.tif"
        cmd.extend(["-c:v", "tiff", "-pix_fmt", "gray"])
    elif variant in ("vfr", "dropped_frames"):
        # We will generate a base raw video first, then remux it
        cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"])

    final_out_path = out_path
    if variant in ("vfr", "dropped_frames", "no_metadata", "split"):
        final_out_path = out_path.with_name(out_path.name + ".tmp.mp4")

    cmd.append(str(final_out_path))

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdin is not None

    actual_frames = []

    for i in range(frames):
        if variant == "dropped_frames" and i % 97 == 0:
            continue  # drop frame

        # Add visual noise or sweep pattern so it's not totally static
        frame = np.full((height, width), (i % 256), dtype=np.uint8)

        # Draw a moving square that matches the DLC tracking nose path
        # t = i / fps
        t = i / fps
        nose_x = int(320 + 200 * np.sin(2 * np.pi * 0.5 * t))
        nose_y = int(180 + 100 * np.cos(2 * np.pi * 0.5 * t))

        # Draw 20x20 white square
        sz = 10
        y0 = max(0, nose_y - sz)
        y1 = min(height, nose_y + sz)
        x0 = max(0, nose_x - sz)
        x1 = min(width, nose_x + sz)
        frame[y0:y1, x0:x1] = 255

        # Encode binary index in top row
        encode_frame_index(frame, i)

        proc.stdin.write(frame.tobytes())
        actual_frames.append(i)

    proc.stdin.close()
    proc.wait()
    assert proc.returncode == 0, f"ffmpeg failed for variant {variant}"

    # Post-processing for special variants
    if variant == "no_metadata":
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(final_out_path),
                "-map_metadata",
                "-1",
                "-c",
                "copy",
                str(out_path),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        final_out_path.unlink()
    elif variant == "split":
        # Split into part 1 (first half) and part 2 (second half)
        mid = (frames // 2) / fps
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(final_out_path),
                "-t",
                str(mid),
                "-c",
                "copy",
                str(out_path.with_name("split_part1.mp4")),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(final_out_path),
                "-ss",
                str(mid),
                "-c",
                "copy",
                str(out_path.with_name("split_part2.mp4")),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        final_out_path.unlink()

        # Save JSON for both
        with open(out_path.with_name("split_part1.json"), "w") as f:
            json.dump({"fps": fps, "frames": len(actual_frames) // 2, "offset": offset}, f)
        with open(out_path.with_name("split_part2.json"), "w") as f:
            json.dump(
                {
                    "fps": fps,
                    "frames": len(actual_frames) - (len(actual_frames) // 2),
                    "offset": offset + mid,
                },
                f,
            )
        return  # Skip writing the main json
    elif variant == "vfr":
        # Alternate 50 ms and 16.7 ms presentation intervals.  A 90 kHz filter
        # and MP4 track timebase represent those intervals exactly; `-fps_mode
        # vfr` preserves them instead of asking ffmpeg to manufacture a
        # constant-rate output.  This makes the ground-truth VFR fixture
        # portable across CI.
        #
        # `-fps_mode`, not the older `-vsync` spelling it replaced: ffmpeg 9.0
        # removed `-vsync` outright, and Chocolatey shipping 9.0 turned a green
        # Windows job red an hour later with no commit in between.  `-fps_mode`
        # has existed since ffmpeg 5.0, so it satisfies every runner we use and
        # matches what `demo.py` already passes.
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(final_out_path),
                "-vf",
                "settb=expr=1/90000,setpts='N*3000+mod(N,2)*1500'",
                "-c:v",
                "libx264",
                "-fps_mode",
                "vfr",
                "-enc_time_base",
                "1:90000",
                "-video_track_timescale",
                "90000",
                str(out_path),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        final_out_path.unlink()

        # We need ffprobe to get the actual frame times, but we'll let the golden tests read them.
        # For ground truth, we can just save it.
    elif variant == "dropped_frames":
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(final_out_path), "-c", "copy", str(out_path)],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        final_out_path.unlink()

    # Save metadata JSON
    meta = {
        "variant": variant,
        "fps": fps,
        "frames_total": len(actual_frames),
        "offset": offset,
        "drift_ms_per_hour": drift_ms_per_hour,
        "expected_indices": actual_frames,
    }

    json_path = (
        out_path.with_suffix(".json")
        if variant != "image_seq"
        else out_path.parent / "metadata.json"
    )
    with open(json_path, "w") as f:
        json.dump(meta, f, indent=2)


def generate_certification_signal(
    out_path: pathlib.Path,
    target_bytes: int = 1_000_000_000,
    *,
    chunk_rows: int = 500_000,
) -> dict[str, int | float]:
    """Write a bounded-memory four-channel 50 kHz fixture of at least target_bytes.

    Fixture generation is separate from measured application processes. Values
    are genuine int16 counts, with two periodic signals, a step at ten seconds
    and seeded noise; timestamps remain strictly chronological across chunks.
    """
    if target_bytes <= 0 or chunk_rows <= 0:
        raise ValueError("Fixture size and chunk size must be positive.")
    rate = 50_000
    rng = np.random.default_rng(214)
    count = 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as output:
        while output.tell() < target_bytes:
            indices = np.arange(count, count + chunk_rows, dtype=np.int64)
            times = indices / rate
            frame = pl.DataFrame(
                {
                    "time": times,
                    "ch0": (np.sin(2 * np.pi * times) * 32000).astype(np.int16),
                    "ch1": ((indices % 2000 - 1000) * 32).astype(np.int16),
                    "ch2": np.where(indices >= 10 * rate, 32000, 0).astype(np.int16),
                    "ch3": rng.integers(-5000, 5001, chunk_rows, dtype=np.int16),
                }
            )
            frame.write_csv(output, include_header=count == 0)
            count += chunk_rows
    return {"samples": count, "rate_hz": rate, "bytes": out_path.stat().st_size}


def generate_signal(
    out_path: pathlib.Path, duration_s: float, rate: float = 50000.0, variant: str = "base"
) -> None:
    """Generate 4-channel 16-bit time series data."""
    n_points = int(duration_s * rate)
    t = np.arange(n_points) / rate

    # 4 channels:
    # 0: Sine wave 1Hz
    # 1: Sine sweep 1Hz -> 100Hz
    # 2: Step event at exactly t=duration/2
    # 3: Random noise

    ch0 = np.sin(2 * np.pi * 1.0 * t)
    ch1 = np.sin(2 * np.pi * (1.0 + (99.0 * t / duration_s)) * t)

    step_idx = n_points // 2
    step_t = float(t[step_idx])
    ch2 = np.zeros(n_points)
    ch2[step_idx:] = 1.0

    ch3 = np.random.randn(n_points)

    # Scale to 16-bit int range (-32768, 32767) but keep as float for CSV
    ch0 = (ch0 * 32000).astype(np.float64)
    ch1 = (ch1 * 32000).astype(np.float64)
    ch2 = (ch2 * 32000).astype(np.float64)
    ch3 = (ch3 * 5000).astype(np.float64)

    df = pl.DataFrame({"time": t, "ch0": ch0, "ch1": ch1, "ch2": ch2, "ch3": ch3})

    # Apply pathologies
    if variant == "epoch_ns":
        df = df.with_columns((pl.col("time") * 1e9).cast(pl.Int64).alias("time"))
    elif variant == "iso8601":
        # Convert to datetime string
        import datetime

        base_dt = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.UTC)

        def to_iso(val: float) -> str:
            dt = base_dt + datetime.timedelta(seconds=val)
            return dt.isoformat()

        df = df.with_columns(pl.col("time").map_elements(to_iso, return_dtype=pl.Utf8))
    elif variant == "tz_naive":
        import datetime

        base_dt = datetime.datetime(2026, 1, 1, 12, 0, 0)

        def to_naive(val: float) -> str:
            dt = base_dt + datetime.timedelta(seconds=val)
            return dt.isoformat()

        df = df.with_columns(pl.col("time").map_elements(to_naive, return_dtype=pl.Utf8))
    elif variant == "time_only":
        import datetime

        base_dt = datetime.datetime(2026, 1, 1, 12, 0, 0)

        def to_time(val: float) -> str:
            dt = base_dt + datetime.timedelta(seconds=val)
            return dt.strftime("%H:%M:%S.%f")

        df = df.with_columns(pl.col("time").map_elements(to_time, return_dtype=pl.Utf8))
    elif variant == "non_monotonic":
        # Shuffle a block of 1000 rows
        if n_points > 2000:
            df_head = df[:1000]
            df_shuffle = df[1000:2000].sample(fraction=1.0, seed=42)
            df_tail = df[2000:]
            df = pl.concat([df_head, df_shuffle, df_tail])
    elif variant == "duplicates":
        if n_points > 100:
            df = pl.concat([df[:100], df[99:101], df[100:]])
    elif variant == "clock_jump":
        if n_points > 1000:
            # Jump backward by 1 second at row 1000
            t_col = df["time"].to_numpy().copy()
            t_col[1000:] -= 1.0
            df = df.with_columns(pl.Series("time", t_col))
    elif variant == "nan_gap_sentinel":
        # Insert NaNs, a big gap, and sentinels
        ch0_col = df["ch0"].to_numpy().copy()
        t_col = df["time"].to_numpy().copy()

        if n_points > 2000:
            ch0_col[100:200] = np.nan
            ch0_col[500:600] = -9999  # sentinel

            # gap: remove rows 1000 to 1500
            mask = np.ones(n_points, dtype=bool)
            mask[1000:1500] = False

            df = pl.DataFrame(
                {
                    "time": t_col[mask],
                    "ch0": ch0_col[mask],
                    "ch1": df["ch1"].to_numpy()[mask],
                    "ch2": df["ch2"].to_numpy()[mask],
                    "ch3": df["ch3"].to_numpy()[mask],
                }
            )

    # Write CSV
    if variant == "euro_dialect":
        # Convert floats to string with comma, separator is semicolon
        def to_comma(x: float) -> str:
            return str(x).replace(".", ",")

        df_str = df.select(
            [pl.col(c).map_elements(to_comma, return_dtype=pl.Utf8) for c in df.columns]
        )
        df_str.write_csv(out_path, separator=";")
    elif variant == "bom":
        _ = df.write_csv().encode(
            "utf-8-sig"
        )  # not natively supported by polars directly to file with BOM
        with open(out_path, "wb") as f:
            f.write(b"\xef\xbb\xbf")
            f.write(df.write_csv().encode("utf-8"))
    elif variant == "units_row":
        with open(out_path, "w", encoding="utf-8") as ft:
            ft.write("time,ch0,ch1,ch2,ch3\n")
            ft.write("s,V,V,V,V\n")
            ft.write(df.write_csv(include_header=False))
    else:
        df.write_csv(out_path)

    # Write JSON metadata
    meta = {"variant": variant, "rate": rate, "duration_s": duration_s, "step_event_time": step_t}
    with open(out_path.with_suffix(".json"), "w", encoding="utf-8") as fj:
        json.dump(meta, fj, indent=2)


def generate_dlc_tracking(out_path: pathlib.Path, duration_s: float, fps: float = 30.0) -> None:
    """Generate dummy DeepLabCut multi-index CSV data."""
    n_points = int(duration_s * fps)
    t = np.arange(n_points) / fps

    # Nose drives the overall trajectory (slow macroscopic movement)
    trajectory_freq = 0.2
    nose_x = 320 + 200 * np.sin(2 * np.pi * trajectory_freq * t)
    nose_y = 180 + 100 * np.cos(2 * np.pi * trajectory_freq * t)

    # Body center is located behind the nose
    body_x = nose_x - 30
    body_y = nose_y + 40

    # Legs oscillate (stride) relative to the body in strict antiphase (180 degrees)
    stride_freq = 1.5
    stride_amp = 40

    l_leg_x = body_x + stride_amp * np.sin(2 * np.pi * stride_freq * t)
    l_leg_y = body_y + 20

    r_leg_x = body_x + stride_amp * np.sin(2 * np.pi * stride_freq * t + np.pi)
    r_leg_y = body_y + 20

    # Static likelihood
    likelihood = np.ones(n_points) * 0.95

    with open(out_path, "w") as f:
        # Write multi-index header
        f.write(
            "scorer,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model,DLC_resnet50_model\n"
        )
        f.write("bodyparts,nose,nose,nose,l_leg,l_leg,l_leg,r_leg,r_leg,r_leg\n")
        f.write("coords,x,y,likelihood,x,y,likelihood,x,y,likelihood\n")

        for i in range(n_points):
            f.write(
                f"{i},{nose_x[i]:.2f},{nose_y[i]:.2f},{likelihood[i]:.2f},"
                f"{l_leg_x[i]:.2f},{l_leg_y[i]:.2f},{likelihood[i]:.2f},"
                f"{r_leg_x[i]:.2f},{r_leg_y[i]:.2f},{likelihood[i]:.2f}\n"
            )


def generate_openephys_binary(out_path: pathlib.Path, duration: float = 60.0) -> None:
    """Generate a mock OpenEphys Binary format dataset."""
    import json

    # OpenEphys folder structure
    exp_dir = out_path / "experiment1" / "recording1"
    cont_dir = exp_dir / "continuous" / "Acquisition_Board-100.Rhythm_Data"
    cont_dir.mkdir(parents=True, exist_ok=True)

    # Generate 4-channel sine waves, 30kHz
    fs = 30000.0
    num_samples = int(duration * fs)
    num_channels = 4

    t = np.arange(num_samples) / fs
    data = np.zeros((num_samples, num_channels), dtype=np.int16)

    for i in range(num_channels):
        freq = 2.0 * (i + 1)
        data[:, i] = (np.sin(2 * np.pi * freq * t) * 1000).astype(np.int16)

    # OpenEphys expects multiplexed binary: sample0_ch0, sample0_ch1, ..., sample1_ch0, ...
    with open(cont_dir / "continuous.dat", "wb") as f:
        f.write(data.tobytes())

    # Write timestamps
    np.save(cont_dir / "timestamps.npy", np.arange(num_samples, dtype=np.int64))

    # Write structure.oebin
    oebin = {
        "continuous": [
            {
                "folder_name": "Acquisition_Board-100.Rhythm_Data/",
                "sample_rate": fs,
                "source_processor_name": "Acquisition Board",
                "source_processor_id": 100,
                "stream_name": "Rhythm Data",
                "recorded_processor": "Record Node",
                "recorded_processor_id": 104,
                "num_channels": num_channels,
                "channels": [
                    {
                        "channel_name": f"CH{i + 1}",
                        "description": "Continuous Channel",
                        "identifier": f"continuous.{i}",
                        "history": "Acquisition Board-100",
                        "bit_volts": 0.195,
                        "units": "uV",
                    }
                    for i in range(num_channels)
                ],
            }
        ],
        "events": [],
        "spikes": [],
    }

    with open(exp_dir / "structure.oebin", "w") as f:
        json.dump(oebin, f, indent=4)


_GENERATED_SUBDIRS = {"videos", "signals", "openephys_mock", "sample_session", "demo_session"}


def _clean_generated(fixtures_dir: pathlib.Path) -> None:
    """Delete only auto-generated subdirs; permanent .avv fixture files are never touched."""
    for name in _GENERATED_SUBDIRS:
        p = fixtures_dir / name
        if p.exists():
            shutil.rmtree(p)


#: Local wall-clock start of the generated demo session. Fixed rather than
#: "now", so the GIF and its screenshots are byte-comparable between runs.
DEMO_SESSION_LOCAL_START = "2026-01-09_09-35-24"
#: The rig's UTC offset, recovered by the loader from the difference between the
#: directory name above and the epoch written into ``sync_messages.txt``. +1 h
#: is a real zone and is not the machine's own, so a wrong assumption shows up.
DEMO_SESSION_UTC_OFFSET_HOURS = 1


def generate_demo_session(
    out_path: pathlib.Path,
    tracking_src: pathlib.Path,
    *,
    duration: float = 10.0,
    sample_rate: float = 30000.0,
) -> None:
    """Build an Open Ephys session that declares its own wall clock.

    ``openephys_mock`` cannot serve this purpose and should not be bent into it.
    It has no ``sync_messages.txt``, so it declares no absolute instant, so
    ``_RecordingClock`` cannot place a camera against it -- and a session
    overview with no video in it does not show the thing this application is
    for, which is several sources moving on one clock. It is also depended on by
    tests that assert the *unclocked* path, which is worth keeping.

    So this is a second, complete session: a record directory named in local
    time, a ``sync_messages.txt`` naming the same instant in UTC, and a camera
    whose filename carries its own start. The loader recovers the rig's UTC
    offset from the difference between the first two and places the camera by
    the third -- exercising the real intake rather than a staged arrangement.
    """
    import datetime
    import json

    record_dir = out_path / DEMO_SESSION_LOCAL_START / "Record Node 104"
    exp_dir = record_dir / "experiment1" / "recording1"
    cont_dir = exp_dir / "continuous" / "Acquisition_Board-100.Rhythm_Data"
    cont_dir.mkdir(parents=True, exist_ok=True)

    fs = sample_rate
    num_samples = int(duration * fs)
    num_channels = 4
    t = np.arange(num_samples) / fs
    data = np.zeros((num_samples, num_channels), dtype=np.int16)
    for index in range(num_channels):
        data[:, index] = (np.sin(2 * np.pi * 2.0 * (index + 1) * t) * 1000).astype(np.int16)
    (cont_dir / "continuous.dat").write_bytes(data.tobytes())
    np.save(cont_dir / "timestamps.npy", np.arange(num_samples, dtype=np.int64))

    oebin = {
        "continuous": [
            {
                "folder_name": "Acquisition_Board-100.Rhythm_Data/",
                "sample_rate": fs,
                "source_processor_name": "Acquisition Board",
                "source_processor_id": 100,
                "stream_name": "Rhythm Data",
                "recorded_processor": "Record Node",
                "recorded_processor_id": 104,
                "num_channels": num_channels,
                "channels": [
                    {
                        "channel_name": f"CH{i + 1}",
                        "description": "Continuous Channel",
                        "identifier": f"continuous.{i}",
                        "history": "Acquisition Board-100",
                        "bit_volts": 0.195,
                        "units": "uV",
                    }
                    for i in range(num_channels)
                ],
            }
        ],
        "events": [],
        "spikes": [],
    }
    (exp_dir / "structure.oebin").write_text(json.dumps(oebin, indent=4), encoding="utf-8")

    # The one absolute instant in the format. Written as UTC milliseconds for
    # the same moment the directory name states in local time, so the loader can
    # recover the offset between them rather than assuming a zone.
    local_start = datetime.datetime.strptime(DEMO_SESSION_LOCAL_START, "%Y-%m-%d_%H-%M-%S")
    utc_start = local_start - datetime.timedelta(hours=DEMO_SESSION_UTC_OFFSET_HOURS)
    software_ms = int(utc_start.replace(tzinfo=datetime.UTC).timestamp() * 1000)
    (exp_dir / "sync_messages.txt").write_text(
        f"Software Time: {software_ms}@1000Hz\n"
        "Start Time for Record Node 104 (Acquisition Board-100) - Rhythm Data @30000Hz: 0\n",
        encoding="utf-8",
    )

    # A camera that started two seconds into the recording, named the way an
    # acquisition machine names one. The loader parses the time out of the
    # filename and places it; nothing here declares an offset.
    #
    # Beside the record directory, not inside it: `_camera_items` excludes
    # anything under the record-node tree, because a video in there is part of
    # the acquisition's own output rather than a camera recorded alongside it.
    camera_start = local_start + datetime.timedelta(seconds=2)
    camera_name = f"camera_side_{camera_start.strftime('%Y-%m-%d_%H-%M-%S')}.mp4"

    # Drawn by the demo generator, not copied from `videos/`. Those are frame-
    # index test patterns for the golden sync tests: near-black by design, with
    # the frame number encoded in a strip. Correct for asserting which frame is
    # displayed, and useless as a picture of the application working -- a video
    # pane showing black is what the overview animation used to be made of.
    from avialsync.demo import _generate_video

    _generate_video(
        out_path / camera_name,
        lambda _value, _message: None,
        lambda: False,
        0,
        100,
        duration=max(1.0, duration - 2.0),
    )
    shutil.copy(tracking_src, out_path / f"{pathlib.Path(camera_name).stem}_tracking.csv")


def generate_frame_strobe(
    out_path: pathlib.Path,
    fps: float,
    frame_count: int,
    *,
    offset: float = 0.25,
    width: float = 0.004,
    rate: float = 1000.0,
) -> None:
    """Write the camera's exposure strobe as a DAQ would have recorded it.

    The sample session had nothing to align *from*. Its analogue channels carry
    no events, and its one logical line has a single edge -- a step, not a
    train -- so the demo screenshots documented an evidence-based alignment the
    fixture could not perform, and shipped a picture of "No mapping proposed"
    for as long as they had existed.

    Derived from the video's own frame timestamps rather than invented beside
    them, so pulse *i* really is the exposure that produced frame *i* and the
    alignment demonstrated is a true one. *offset* stands for the DAQ having
    been started a quarter-second before the camera, which is the thing the
    alignment then recovers.
    """
    import bisect

    # The frame times are computed from the rate this generator just encoded
    # at, not read back out of the file. Opening the video would build its
    # sidecar cache as a side effect, and that cache records the file's mtime
    # -- so generating the fixtures twice produced two different `meta.json`
    # files and CI's determinism check failed on a number that is not about
    # the fixture at all. The camera is CFR by construction here, so the rate
    # is exact.
    rises = [index / fps + offset for index in range(frame_count)]
    step = 1.0 / rate
    samples = int((rises[-1] + width + 0.2) / step)

    rows = ["t,cam_strobe"]
    for index in range(samples):
        t = index * step
        previous = bisect.bisect_right(rises, t) - 1
        high = previous >= 0 and t < rises[previous] + width
        rows.append(f"{t:.6f},{1.0 if high else 0.0:.1f}")
    out_path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--small", action="store_true", help="Generate tiny files for fast tests")
    parser.add_argument("--big", action="store_true", help="Generate 1-hour files for perf testing")
    args = parser.parse_args()

    fixtures_dir = pathlib.Path(__file__).parent.parent / "tests" / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    _clean_generated(fixtures_dir)

    vid_dir = fixtures_dir / "videos"
    sig_dir = fixtures_dir / "signals"
    vid_dir.mkdir()
    sig_dir.mkdir()

    # 1. Generate Videos
    if args.small:
        frames = 120  # 4 s @ 30 fps — enough for seed-42 golden seeks (max frame 91)
        fps = 30.0
    elif args.big:
        frames = 30 * 3600
        fps = 30.0
    else:
        frames = 30 * 10
        fps = 30.0

    generate_video(vid_dir / "camera_1.mp4", fps, frames)
    generate_video(vid_dir / "camera_2.mp4", fps, frames, offset=2.5)
    generate_video(vid_dir / "camera_3.mp4", fps, frames, offset=-1.0, drift_ms_per_hour=360.0)

    generate_video(vid_dir / "high_10bit.mp4", fps, frames, "high_10bit")
    generate_video(vid_dir / "mono_12bit.mp4", fps, frames, "mono_12bit")
    generate_video(vid_dir / "vfr.mp4", fps, frames, "vfr")
    generate_video(vid_dir / "dropped_frames.mp4", fps, frames, "dropped_frames")
    generate_video(vid_dir / "no_metadata.mp4", fps, frames, "no_metadata")
    generate_video(vid_dir / "img_seq", fps, frames, "image_seq")
    generate_video(vid_dir / "split.mp4", fps, frames, "split")

    # 2. Generate Signals
    if args.small:
        base_dur = 2
        path_dur = 1
    elif args.big:
        base_dur = 3600
        path_dur = 10
    else:
        base_dur = 10
        path_dur = 10

    generate_signal(sig_dir / "signal_base.csv", base_dur, variant="base")
    generate_signal(sig_dir / "signal_epoch_ns.csv", path_dur, variant="epoch_ns")
    generate_signal(sig_dir / "signal_iso8601.csv", path_dur, variant="iso8601")
    generate_signal(sig_dir / "signal_tz_naive.csv", path_dur, variant="tz_naive")
    generate_signal(sig_dir / "signal_time_only.csv", path_dur, variant="time_only")
    generate_signal(sig_dir / "signal_non_monotonic.csv", path_dur, variant="non_monotonic")
    generate_signal(sig_dir / "signal_duplicates.csv", path_dur, variant="duplicates")
    generate_signal(sig_dir / "signal_clock_jump.csv", path_dur, variant="clock_jump")
    generate_signal(sig_dir / "signal_euro_dialect.csv", path_dur, variant="euro_dialect")
    generate_signal(sig_dir / "signal_bom.csv", path_dur, variant="bom")
    generate_signal(sig_dir / "signal_units_row.csv", path_dur, variant="units_row")
    generate_signal(sig_dir / "signal_nan_gap_sentinel.csv", path_dur, variant="nan_gap_sentinel")
    # Known clocks, known timing error: what the sync confidence labels are
    # checked against (D-201). Tests also regenerate it into their tmp dirs.
    generate_sync_ground_truth(sig_dir / "sync_ground_truth.npz")

    # 3. Generate DLC tracking data (match default video length of 10s)
    generate_dlc_tracking(sig_dir / "tracking_dlc.csv", 10.0, fps)

    # 4. Generate OpenEphys data
    generate_openephys_binary(fixtures_dir / "openephys_mock", 10.0)

    # 5. Create Sample Session
    sample_dir = fixtures_dir / "sample_session"
    sample_dir.mkdir(parents=True)
    # Just copy camera 1 and base signal for a tiny sample dataset
    shutil.copy(vid_dir / "camera_1.mp4", sample_dir / "camera_1.mp4")
    shutil.copy(vid_dir / "camera_1.json", sample_dir / "camera_1.json")
    shutil.copy(sig_dir / "signal_base.csv", sample_dir / "signal_base.csv")
    shutil.copy(sig_dir / "signal_base.json", sample_dir / "signal_base.json")
    shutil.copy(sig_dir / "tracking_dlc.csv", sample_dir / "tracking_dlc.csv")
    generate_frame_strobe(sample_dir / "frame_triggers.csv", fps, frames)

    # 6. A session that declares its own wall clock, for the overview animation.
    # Honours --small like every other fixture: at the full rate and duration
    # this writes 4.8 MB of ephys, which is not what a test run should pay to
    # have on disk, and CI generates the fixtures twice to check determinism.
    generate_demo_session(
        fixtures_dir / "demo_session",
        sig_dir / "tracking_dlc.csv",
        duration=4.0 if args.small else 10.0,
        sample_rate=2000.0 if args.small else 30000.0,
    )

    # Copy OpenEphys to examples/data for user testing
    example_openephys = pathlib.Path("examples/data/openephys_mock")
    if example_openephys.exists():
        shutil.rmtree(example_openephys)
    shutil.copytree(fixtures_dir / "openephys_mock", example_openephys)

    print("Fixtures generated successfully.")


if __name__ == "__main__":
    main()
