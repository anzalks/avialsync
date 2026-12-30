# Development and release

For people running AvialSync from a Git checkout, building the documentation, or cutting a release.
People who installed a release artifact or `pip install avialsync` do not need any of this; see
[Installation](../install.md).

[CONTRIBUTING.md](https://github.com/anzalks/avialsync/blob/main/CONTRIBUTING.md) holds the
contribution rules and the four-command gate every change must pass; `AGENTS.md` is the canonical
source for architecture rules.

## Source checkout

```bash
conda create -n avialsync python=3.12 -y
conda run -n avialsync pip install -e ".[dev]"
QT_QPA_PLATFORM=offscreen conda run -n avialsync pytest -x -q
```

The `.[dev]` install supplies everything needed to run and test the application. Nothing the
*application* does needs a media runtime on the machine.

`tools/make_fixtures.py` is the one exception, and it is a build-time tool rather than part of the
app: it shells out to `ffmpeg` to encode the test videos, so a checkout that wants to regenerate
fixtures needs FFmpeg on `PATH`. CI installs it for that reason alone.

### Windows checkout

Install Python 3.11 or 3.12. There is nothing else to place by hand: the application's decoding,
proxy generation, and clip export all come with the Python packages.

To regenerate test fixtures you also need FFmpeg; `winget install --id Gyan.FFmpeg.Shared -e` is a
suitable route. Do not use conda's FFmpeg package for a checkout — it can conflict with the Qt
DLLs.

```powershell
conda run -n avialsync avialsync
conda run -n avialsync python tools/launch_demo.py
conda run -n avialsync avialsync demo
```

After `conda activate avialsync`, the equivalent commands are `avialsync` and
`python C:\path\to\avialsync\tools\launch_demo.py`. The `python` prefix is required for the demo
script: running a `.py` file directly can use Windows' unrelated file association. The launcher
delegates to `avialsync demo`, so both paths behave identically.

## The demo session

`avialsync demo` creates four calibrated camera angles (`pose-3d/calibration.toml`: three 30 fps CFR
views and one VFR view, arranged in a `2 × 2` grid) of a mouse walking in a diagonal quadrupedal
gait across an 11-rung horizontal ladder prop (`pose-3d/Horizontal Ladder_prop.toml`), together with
one 9-point 3D forelimb-and-head pose table (`pose.csv`), four per-camera editable 2D tracking
tables (`pose_camera_*.csv`), a four-channel sensor trace, and a two-channel ephys/TTL trace with
gaps (6 plotted channels in all) in your platform application-data folder. Camera 2 carries a
`+1.234 s` offset and camera 3 carries a `3600 ms/h` (`3.6 s` per hour) clock drift across both its
video frames and its 2D tracking table, giving alignment and proofreading tools (**Fix Tracker** and
**Show Original Tracking**) a verifiable answer out of the box while keeping **3D reprojection**,
**Body-part names**, and **2D skeleton** off by default for interactive toggling. First-run
generation appears in a non-modal progress-and-log dialog, and later runs validate the schema header
and reuse the cached files. Once the demo workspace populates, a non-modal **Welcome to Demo Mode**
workspace guide marks all 11 window regions (including **Status Bar** and **Cache & Tasks**) and
links to Read the Docs (suppressed under `--smoke-test`).

The demo and guide screenshot tools generate short synthetic camera, signal, and frame-strobe files
in a temporary directory. They do not depend on ignored test fixtures, touch acquisition data, or
require `tools/make_fixtures.py`:

```bash
conda run -n avialsync python tools/generate_demo_screenshots.py
conda run -n avialsync python tools/generate_guide_screenshots.py
```

The second writes the annotated guide images, where a red box marks the control each step refers to.
Both pin the application appearance and wait for the camera frame to be painted; the sync guide also
loads generated frame-strobe evidence and captures a completed preview, the batch-import review dialog,
and **Align → Align Camera Frame Timings…**. The **Log** tab image adds
generated text attributed to `synthetic_rig_log.txt`.

`tools/generate_feature_screenshots.py` (with `tools/_feature_surface_shots.py` and
`tools/_feature_tracking_shots.py`) writes the `feature_*` images from synthetic calibrated camera
views. It clicks three ladder rungs (tagging one raised), sets side rails and extrapolates the run,
places a measured two-roller belt from four top corners and a second belt from one camera's side
view, configures click-placed ball geometry and tracks a belt mark and three ball landmarks, places a
14-shape **Arena / Apparatus** with dashed behavioral zones, and clicks wheel bar ends in two cameras,
then captures the camera overlays and reconstructed 3D viewer. It also captures the Props editors,
wheel fit review and acceptance, **Arena ROIs & Masks** (including multi-well and polygon vertex
controls), **Calibrate Physical Space from ROI**, **Map Tracking to Physical Space**, **Run Video
Tracker / Analyzer**, **Edits** (with the 1–9 ethogram bar and prop/ROI/calibration rows),
**Exports**, **Values** (with grouped bank summaries), **Grouped** and **Heatmap** plot modes, 2P
**Imaging** colormaps, **Stimulus blinker** circles, **Export Annotation Grid…**, the `3×` precision
loupe and epipolar guides, dual-mode **3D reprojection skeleton**, **Pick Reprojection Markers…**,
**Pick Prop Tracking Features…**, **Export Changes…**, the **Welcome to Demo Mode** workspace guide
(captured over a live 4-camera horizontal-ladder demo window), Tasks, File → Cache, View → Overlays,
the command palette, Preferences, and Light theme. It pins the appearance without changing saved
preferences. The screenshots are reproducible from the script, and their mesh and bar geometry comes
from the accepted app models, not image annotations.

```bash
conda run -n avialsync python tools/generate_feature_screenshots.py
```

The stimulus-grid assets use a separate synthetic scene and the real File → Export Stimulus Grid
workflow:

```bash
conda run -n avialsync python tools/generate_stimulus_grid_demo.py
```

It writes the event-selection and slow-motion screenshots, the exported-frame still, and the demo
MP4 under `docs/_static/screenshots/`.

Preview clips of your own recordings are a separate, local-only tool. It opens one recording per
folder under `data/` through the real drop-and-open path, plays 20 seconds over the span every
loaded source covers, and writes an MP4, a preview PNG and a JSON report for each:

```bash
conda run -n avialsync python tools/record_demo_videos.py --list   # what it would record
conda run -n avialsync python tools/record_demo_videos.py          # one clip per data/ subfolder
conda run -n avialsync python tools/record_demo_videos.py <folder> # one recording
```

Each run writes a new dated folder under the git-ignored `data/demo_videos/` and never overwrites
an earlier one. It reads the recordings and changes nothing beside them; preferences, recovery and
the cache go to a temporary folder that is removed afterwards. The clips show where the sources
currently sit on the timeline, not a verified alignment, and they are not published assets.

The front-page GIF is different: the committed `aol_session_overview.gif` is real AOL recording
footage, made from the `09-35-24` session kept (git-ignored) at the repository root. Its source
recording is not in git, so the exact public asset cannot be reproduced from a clean checkout.
Rebuild it from that folder:

```bash
conda run -n avialsync python tools/generate_session_screenshot.py 09-35-24 \
    --out docs/_static/screenshots/aol_session_overview.gif
```

Writing to that path applies `HERO_PRESET` in the script, the view arranged by hand for the front
page: window size and pane splits, the Props page on the saved wheel, the full video overlay with no
body-part names, each camera's zoom and pan, the 3D up axis, azimuth, elevation and zoom, the start
time (10.296 s), the 0.5x rate, and the wheel's encoder offset (0.121 s), with a check that the wheel
turns in reverse. Options given on the command line override single values. To change the framing,
arrange the view in the app, read the corner readouts, and edit `HERO_PRESET` rather than passing
flags, so the next rebuild keeps it. Prop v3 records store camera and encoder paths relative to the
prop file (`pose-3d/<name>_prop.toml`), so moving the whole recording folder together preserves
them. The script reads the recording and writes only its `--out`
file. Do not rebuild that GIF from any other acquisition unless its use for public release is
approved. With another folder or output the generator applies none of the preset:

```bash
conda run -n avialsync python tools/generate_session_screenshot.py            # the fixture session
conda run -n avialsync python tools/generate_session_screenshot.py <folder>  # your own recording
```

It opens the folder through the real drop-and-open path, so the layout in the image is the one a
session plugin produced rather than a staged arrangement.

Without `--out` the output is `docs/_static/screenshots/session_overview.gif`, which no page
references; that default is a fixture smoke test, not a replacement for the public hero.

With no argument it uses `tests/fixtures/demo_session`, generated by `make_fixtures`: an Open Ephys
tree that declares its own wall clock in `sync_messages.txt`, with a camera placed by the timestamp
in its filename. That default is the point — the animation used to *require* a real recording
folder, so the one image at the top of the README could only be rebuilt by whoever had the field
data on their machine, and tooling must not assume anyone's private data is available.

Its camera is drawn by `avialsync.demo`, not copied from `tests/fixtures/videos/`. Those are
frame-index test patterns for the golden sync tests: near-black by design, with the frame number in
a strip. Correct for asserting *which* frame is displayed, and useless as a picture of the
application working.

The Fix Identities tutorial has its own generator, which needs no data of yours:

```bash
conda run -n avialsync python tools/generate_identity_screenshots.py
```

It draws two animals crossing paths, writes a pose file that exchanges their identities at a known
frame, and opens both through the drop scanner's routing, then walks the panel and writes only
`identity_*.png`, `identity_swap.gif` and `tracking_source_card.png` under `docs/_static/screenshots/`. The scene is generated, and every file it shows is named
`synthetic_*` so the images say so themselves; the tutorial says so in words as well. The one thing
supplied by hand is the answer to the import review dialog (overlay role and target video), which is
modal.

All four share `tools/screenshot_kit.py`, which pins the two things that otherwise make an image a
photograph of the developer's machine:

- **`pin_appearance`** forces the documented theme without persisting it, so the images do not
  follow whoever last changed their preference.
- **`pin_layout`** re-seeds the first-run splitter ratios. `MainWindow` restores saved geometry, so
  a developer who has ever dragged a splitter photographs their own arrangement — one run produced
  an 85px video pane with a blank band under the plots, which reads as a layout bug rather than as
  the personal setting it was. Call it after `show()` and a `settle()`; a splitter redistributes on
  its first real resize, so seeding earlier seeds nothing.

`settle()` also flushes `DeferredDelete`, which `processEvents` deliberately does not deliver. Qt
holds those until an event loop returns, and these scripts never run one, so a replaced widget is
only removed from its layout and keeps painting at its last geometry — the sidebar's "No sensor data
loaded." note used to appear on top of the source card that replaced it, in an image where a real
user sees no such frame.

**Do not run any of them under `QT_QPA_PLATFORM=offscreen`:** the offscreen plugin has no native
menu bar, so Qt draws one inside the window and every capture gains a File/View/Help strip a real
macOS user never sees.

Capture at 1280x800 and 640x480 as well as a wider size. Playback and status live outside the
Data Streams header, so the narrower captures check the compact controls and the plot control strip
(which wraps cleanly onto two rows on narrow panes) rather than a header crowded with unrelated
buttons.

## Building the documentation

The site is built with Read the Docs from `.readthedocs.yaml`. Local preview:

```bash
conda run -n avialsync pip install -e ".[docs]"
conda run -n avialsync sphinx-build -W --keep-going -b html docs docs/_build/html
```

`-W` matches CI, where a Sphinx warning fails the build.

### Read the Docs integration

`.readthedocs.yaml` pins Ubuntu 24.04, Python 3.12, and the `docs` extra with
`fail_on_warning: true`, publishing to `https://avialsync.readthedocs.io/`. The Read the Docs
GitHub App delivers branch pushes and tags automatically (`latest` tracks `main`; `stable` tracks
the newest version tag) with no credentials stored in this repository. If the repository ever
changes owner, re-authorize repository access under **GitHub → Settings → Applications → Read the
Docs** so webhook builds continue.

## Releases

GitHub Actions is the sole publisher for release artifacts and PyPI distributions. Do not upload
packages from a developer workstation. A release tag runs cross-platform validation, builds the
wheel and source distribution, and smoke-tests the wheel in a clean environment before building the
platform installers. PyPI publishing starts only after every installer succeeds, and GitHub creates
the release last. The workflow pins and verifies the AppImage build tool before creating the Linux
AppImage; no package-upload token or repository variable is needed.

Two things must exist before a tag can complete, and neither lives in this repository. Both fail
late — after every installer has already been built — so confirm them before tagging:

1. **PyPI trusted publishing** for the `avialsync` project, naming this repository, the `Release`
   workflow, and the `pypi` environment. If the `pypi` GitHub environment has required reviewers,
   the release waits for an approval rather than failing.
2. **A tag reachable from `main`.** The workflow refuses to publish a side branch, and it requires
   the tag, `pyproject.toml`, `src/avialsync/__init__.py`, `CITATION.cff`, and
   `packaging/conda/meta.yaml` to name one identical version — which is what
   `tools/prepare_release.py` guarantees.

Prepare a tag from a clean `main` checkout with the guarded helper rather than editing versions or
creating tags by hand:

```bash
conda run -n avialsync python tools/prepare_release.py 0.1.0b1 --dry-run
conda run -n avialsync python tools/prepare_release.py 0.1.0b1
```

It validates the version, updates every package-version authority (`pyproject.toml`,
`src/avialsync/__init__.py`, `CITATION.cff`, and `packaging/conda/meta.yaml`), builds and checks the
wheel/sdist, commits the change, creates annotated `v0.1.0b1`, and pushes it. That tag starts the
guarded release workflow, and Read the Docs moves `stable` to it through its GitHub App. The helper
permits only the offline `graphify-out/graph.json` as a pre-existing dirty file; commit or resolve
every other change first.

The distributions carry the package and nothing else. The wheel holds `avialsync/` and a copy of
`CITATION.cff` under `avialsync/resources/`, which is what **Help → Cite AvialSync** shows in an
installed copy; the frozen installers bundle both `CITATION.cff` and the root `LICENSE` file (plus
third-party wheel license notices). The sdist is the package source,
`pyproject.toml`, `README.md`, `LICENSE` and `CITATION.cff` — no tests, CI configuration, agent
notes, packaging scripts or example data. Clone the repository to run the tests.

The four files are updated together or not at all: every declaration is matched before the first
write, and `--dry-run` performs the same matching, so a reformatted file stops the release with the
tree untouched. One field is deliberately left for after the release: the `sha256` in
`packaging/conda/meta.yaml` is the checksum of the sdist PyPI serves, which does not exist until the
tag has published. Fill it in from the published sdist when submitting the conda-forge update.

### Unsigned distribution and ad-hoc macOS sealing

Official AvialSync desktop installers (`AvialSync-Setup.exe`, `AvialSync.dmg`, `AvialSync.AppImage`)
ship intentionally as **unsigned open-source builds** distributed directly from GitHub Releases rather
than through the Apple App Store or Microsoft Store (`D-261`). No Apple Developer or Windows
code-signing secrets are required for a release tag to build and publish:

- On macOS, `release.yml` automatically runs `packaging/macos/sign_notarize.sh adhoc dist/AvialSync.app`
  to re-sign every nested Mach-O binary and framework bottom-up with a uniform ad-hoc signature (`-`)
  and verifies that no vendor `TeamIdentifier` remains, so Apple Silicon `amfid` launches the app
  cleanly once the user grants the one-time
  [first-launch security approval](../install.md#first-launch-security-warnings).
- Optional `packaging/windows/sign.ps1` and `packaging/macos/sign_notarize.sh sign`/`notarize` steps
  remain gated behind `HAS_*` secret-presence flags so downstream forks that supply their own
  certificates can sign without changing the workflow, while official releases skip them cleanly with
  zero friction.
