# AvialSync

**The Advanced Video and Instrument Alignment Library.**

[![PyPI](https://img.shields.io/pypi/v/avialsync.svg)](https://pypi.org/project/avialsync/)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue.svg)](https://pypi.org/project/avialsync/)
[![CI](https://github.com/anzalks/avialsync/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/anzalks/avialsync/actions/workflows/ci.yml)
[![Documentation](https://readthedocs.org/projects/avialsync/badge/?version=latest)](https://avialsync.readthedocs.io/en/latest/)
[![Licence](https://img.shields.io/badge/licence-AGPL--3.0-blue.svg)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg)](https://github.com/anzalks/avialsync/releases)

AvialSync is a desktop viewer for looking through an experiment in time.

Use it when you have video from one or more cameras together with recordings such as sensors,
electrodes, behavioural tracking, or other time-stamped measurements. It places them on one shared
timeline so you can move to an event and inspect what each recording shows at that moment.

It exists for the case where **the video and the signal have to agree on the same instant**, and the
recordings came off independently-clocked hardware. It is built for visual inspection and careful
alignment: it does not acquire recordings, it does not analyse them for you, and it never silently
changes a scientific timestamp. Your lab can add support for its own file types and workflows
through plugins.

![A one-second loop of three synchronised camera views of a head-fixed mouse with 2D pose overlays,
a triangulated 3D pose drawn as a skeleton, and a running-wheel encoder velocity trace, all
advancing together on one master
timeline.](https://raw.githubusercontent.com/anzalks/avialsync/main/docs/_static/screenshots/aol_session_overview.gif)

*A real recording session: three cameras at 230 fps with per-camera 2D pose drawn over each view,
triangulated 3D pose in a fourth column no wider than one camera view, and the running-wheel encoder
velocity below — one second of it, at the speed it was recorded, every source moving on one master
clock. The whole folder was opened by dropping it
on the window; a [session plugin](https://avialsync.readthedocs.io/en/latest/plugin-guide.html)
recognised the layout and placed each file, including the shared time base and the skeleton the 3D
pane draws. Nothing in AvialSync knows this lab's format.*

## What it gives you

- Several camera recordings playing together on one clock, with forward/reverse `J`/`K`/`L` shuttle
  and detach-to-window layouts (`View → Detach Plots / 3D View / Imaging`, per-camera detachment,
  and pop-out inspector pages) for multi-monitor rigs.
- Sensor, electrode, and tracking traces beside the video, up to 50 kHz across many channels, with
  `Ctrl`-wheel cursor zoom, `Shift`-drag panning, sticky pinned reference rows, and `Stacked`,
  `Grouped`, `Overlaid`, or 2D Viridis `Heatmap` plot modes.
- Two-photon HDF5, OME-TIFF, ScanImage, NWB, and zebrafish behavior/2P sessions on the same clock,
  with multi-plane Z-plane switching, channel overlays, perceptual colormaps (`Viridis`, `Magma`,
  `Inferno`, `Turbo`), false-colour clipping indicators, live pixel intensity readouts, clickable
  polygon ROI contours (**All ROIs** and optional **ROI names**) linked bidirectionally to `ΔF/F`
  or `F` traces, and centred **Mean** / **Max** / **Std** temporal projections, read one image plane
  at a time.
- Alignment by offset, clock drift, per-camera frame-timing sidecars (`Align → Align Camera Frame
  Timings…`), or TTL/event evidence, with the original files left unchanged.
- Notes the acquisition system itself recorded — read out of the file, placed on the same clock,
  and kept read-only so they never mix with your own marks.
- Event marks, draggable point and range annotations (`Shift+M`), configurable `1`–`9` behavioral
  ethogram hotkeys (instant points or start/stop bouts), A/B time ranges, and exports of snapshots or
  selected spans for analysis elsewhere.
- Event-aligned and annotation-aligned grid MP4, per-event trimmed clip, or synchronized `.png`
  frame exports (**Export Stimulus Grid…** and **Export Annotation Grid…**), driven by rising or
  active-low falling TTL thresholds or discrete session triggers (accepted sync pulses, trials,
  recorded log entries, annotations), with optional channel-coloured **Stimulus blinker** circles on
  live video, snapshots, and grids; see the
  [illustrated export demo](https://avialsync.readthedocs.io/en/latest/tutorials/annotating-and-exporting.html#export-an-event-aligned-video-grid-with-its-ttl-trace).
- Correction of a wrong pose estimate by hand — aided by low-confidence hollow rings, motion trails,
  a `3×` pixel-grid zoom loupe, calibrated multi-camera epipolar guide curves, and off-thread
  suspect-frame navigation (`Ctrl+[` / `Ctrl+]`) — saved beside the pose file and exportable either as
  corrected data or as a DeepLabCut or single-view Lightning Pose retraining set.
- Calibrated 3D-to-2D pose reprojection with a live 3D skeleton overlay (solo white or dual-mode
  dashed sky blue beside the 2D skeleton), per-camera marker subset selection, and drop-in
  `*_reprojected.csv` export preserving existing headers, `scorer`, and unselected columns.
- Repair of a tracker that swapped two animals or left/right body parts, by accepting the crossings
  it proposes; the original pose file is never modified.
- Physical apparatus in one Props inspector: wheels, ladders, treadmill belts, balls, and 14
  standardized `Arena / Apparatus` shapes (open field, Y/T/elevated-plus/radial-arm mazes, Barnes,
  water maze, balance beam, rotarod, novel-object zones, pendulums, multi-well plates, and operant
  levers/doors). Ladders are clicked rung by rung or extrapolated from two rungs, with rails or a
  centre beam. Belts and arenas are placed in calibrated 3D cameras or a single metric plane view,
  and balls are placed from calibrated 3D clicks or a single-camera 2D rim circle. Motion comes from
  encoder, displacement, or orientation channels, from camera clicks, or from background optical
  spoke, belt, and speckled-ball proposals (staged outside your recording folder until you accept
  them) and visual operant TTL detectors. Accepted props plot live derived kinematics and export
  frame-matched 3D or kinematics (`*_prop_3d.csv`) and per-camera 2D (`*_prop_2d.csv`) CSVs.
- Click-based ROI physical space calibration (`mm`, `cm`, `m`) without a checkerboard, scoped per
  camera for 2D sources and transforming 3D prop positions into the active arena or ROI frame before
  measuring animal-to-prop distances. Maps 2D or 3D tracking into perspective-corrected coordinates,
  articulated animal body-form morphometry, 2D/3D form overlays, and `time_s`-preserving
  `*_physical_3d.csv` exports, paired with the built-in zero-AI **Classical Particle & Arena
  Tracker** (supporting `<video>_avialroi.toml` arena/multi-well/exclusion ROIs and 4-stage
  wired-animal cable erasure).
- Imported data cached in one per-user folder, never beside your recordings, and cleared from
  **File → Cache**.
- Undo on every edit you make, a recovery snapshot written on quit, and no modal dialog standing
  between you and a file: a damaged recording opens as far as it can and reports the rest.

## Install

**With `pip`**, on Python 3.11 or 3.12:

```bash
python -m pip install avialsync
avialsync
```

That is the whole install. Video decoding, proxy generation, and clip export all run inside the
Python packages, so there is no media runtime to install separately and nothing to configure.

**Or download a desktop installer** from the
[Releases page](https://github.com/anzalks/avialsync/releases) — `AvialSync-Setup.exe`,
`AvialSync.dmg`, or `AvialSync.AppImage` — if you would rather not manage a Python environment.
They bundle everything, install without an administrator password, and ship directly as unsigned
open-source builds (outside the Apple App Store and Microsoft Store), so the first launch asks for a
[one-time OS security approval](https://avialsync.readthedocs.io/en/latest/install.html#first-launch-security-warnings).

One caveat, and it is Qt's rather than AvialSync's: **on Linux**, PySide6 needs the usual desktop
graphics libraries (`libgl1`, `libxkbcommon`, and the xcb set). Every normal desktop already has
them; bare containers and minimal server images do not. No packaging choice removes it.

Apple silicon is required for the `.dmg`, and glibc 2.39+ for the AppImage; outside those, use pip.
See [Installation](https://avialsync.readthedocs.io/en/latest/install.html) for details.

## First session

```bash
avialsync demo
```

That generates and opens a complete sample session in a `2 × 2` camera grid: four calibrated camera
angles (three 30 fps CFR views and one VFR view) of a mouse crossing an 11-rung horizontal ladder
prop, editable 2D forelimb-and-head tracking points and a 3D pose view, and six sensor and ephys
traces. Once loaded, a non-modal **Welcome to Demo Mode** workspace guide marks all 11 regions of
the window (including the **Status Bar** and **Cache & Tasks** controls) so you can confirm the
install and try **Fix Tracker**, **Tracking points**, **Show Original Tracking**, and alignment
before touching your own data. With your own recordings:

1. Drag video, data, imaging, or session folders onto the window, or use **Open Videos…**,
   **Open Sensor/Ephys Data…**, **Open NWB…**, **Open Imaging…**, and **Open Session…** in the left
   panel.
2. Video appears at the top, traces below it.
3. Drag the shared time bar to inspect one moment across every recording.
4. If recordings do not line up, use the synchronization tools to align a visible event or TTL pulse.

A camera with no coverage at the selected time shows **No Footage** rather than a stale frame, and
**Data Streams** shows when each file has data.

## Documentation

Full documentation is at **[avialsync.readthedocs.io](https://avialsync.readthedocs.io/en/latest/)**
— [quickstart](https://avialsync.readthedocs.io/en/latest/quickstart.html),
[first-session tutorial](https://avialsync.readthedocs.io/en/latest/tutorials/first-session.html),
[supported formats](https://avialsync.readthedocs.io/en/latest/formats.html),
[synchronization](https://avialsync.readthedocs.io/en/latest/tutorials/synchronization.html),
[troubleshooting](https://avialsync.readthedocs.io/en/latest/troubleshooting.html),
[plugin guide](https://avialsync.readthedocs.io/en/latest/plugin-guide.html), and a
[technical reference](https://avialsync.readthedocs.io/en/latest/technical/index.html) covering
architecture, data handling, performance, and the development and release process.

## Contributing

Contributions are welcome — see
[CONTRIBUTING.md](CONTRIBUTING.md) for setup, the
four-command gate every change must pass, and the architecture rules that exist because breaking
them caused real bugs. Participation is governed by our
[Code of Conduct](CODE_OF_CONDUCT.md).

Good places to start are format, session, and video-analyzer plugins (`TimeSeriesSource`,
`VideoSource`, `ImagingSource`, `SessionSource`, and `VideoAnalyzerPlugin` — see the
[plugin tutorial](https://avialsync.readthedocs.io/en/latest/plugins/index.html),
[plugin reference](https://avialsync.readthedocs.io/en/latest/plugin-guide.html), and
`avialsync plugin-check`), platform verification on real desktop displays and hardware, and the
[open issues](https://github.com/anzalks/avialsync/issues).

## Licence

AvialSync is free software under the
[GNU AGPL v3 or later](LICENSE). Use it, study it,
modify it, redistribute it. The one condition is reciprocity: if you convey a modified version —
including letting others use it over a network — you publish your changes under the same licence.

Running it in your lab, modifying it for your own use, publishing results, and writing plugins for
your own rig all sit inside this and cost nothing. A plugin that uses only the documented
`TimeSeriesSource`, `VideoSource`, `ImagingSource`, `SessionSource`, and `VideoAnalyzerPlugin`
interfaces is your own work and you choose its licence, so a loader for a proprietary instrument
format need not be published.

There is no dual licence and no contributor agreement — contributions are accepted under the same
AGPL, and opening a pull request is the whole process.
