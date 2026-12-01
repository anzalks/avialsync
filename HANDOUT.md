# AvialSync — Model Handout

Desktop tool for scrubbing time-synchronized multi-camera video with dense time-series data on a single master timeline.  
**Stack:** Python 3.11–3.12, PySide6, PyAV (`av`), pyqtgraph, polars, numpy
**License:** AGPL-3.0-or-later, single licence — no dual licence, no CLA (D-076).  
**Env:** `conda run -n avialsync <cmd>` — every command without exception

> **No phase is open; Phase 9 interface design is delivered (D-167 – D-182).** Completed plans (including the
> finished libmpv → PyAV migration, `archive/plans/MIGRATION_PYAV.md`) are kept in `archive/plans/`
> as record only.

---

## Naming (binding)

| Context | Form |
|---|---|
| Brand / UI / window title | `AvialSync` |
| Module / CLI / PyPI / import paths | `avialsync` (lowercase, one word) |
| Session files | `.avv` |
| Cache | one per-user folder, `<cache root>/sources/<name>-<digest>/` per source (D-160) |
| Sidecars beside data | full source name, dots → `_`, then a tag: `pose_csv_avialfix.csv` (D-160) |

Use `AvialSync` for displayed text and `avialsync` for technical identifiers. Do not invent variants.

---

## Tech Stack

| Layer | Library | Notes |
|---|---|---|
| GUI | `PySide6` | NEVER PyQt5/PyQt6 — license |
| Video | `av` (PyAV) → `import av` | FFmpeg ships inside the wheel. Never QtMultimedia, OpenCV, or libmpv (D-075). No `mpv` import exists anywhere in `src/` or `tests/` — the benchmark comparison arm went too, and two guards in `test_ci_platform_config.py` reject its return (D-086) |
| Plots | `pyqtgraph` | All data via decimation pyramid — never raw arrays >100k samples |
| Data | `polars` + `numpy` | polars for CSV; numpy for pyramid math |
| Build | `hatchling` | `pip install -e .[dev]` |
| Tests | `pytest` + `pytest-qt` | `QT_QPA_PLATFORM=offscreen` for headless |
| Lint | `ruff` | `ruff check --fix . && ruff format .` before finishing |
| Types | `mypy` | `--strict` on `core/`; standard on `ui/` and `loaders/` |

---

## Phase Status

Phases 0–4 complete; P3.5 hardening implemented (measurements pending — see Pending).
Phase 5.1 has frozen the Plugin API v1: time-series plugins
provide chunked ingest only; video sources open asynchronously through the registry,
retain D-006 conversion hooks, and may be discovered through entry points or drop-ins.
P5.4 has an initial implementation: cached TTL-channel extraction and video frame-event alignment
with explicit user acceptance and session provenance. Plugin API 2 (D-220) supersedes v1: plugin
settings, partner pairing (`pairing_controller.py`, AOL via `loaders/aol_pairing.py`), trigger
lines on `ChannelInfo`, tie review, File → Plugins, package drop-ins, `avialsync plugin-check`
(`core/plugin_check.py`). The `avialsync.triggers` group and `aol_microscope_controller.py` /
`engine/aol_trial_search.py` are gone.

**Phase 7 (UX foundations) has landed** on branch `ux_foundations` — WP-0 … WP-12, all thirteen
packages. It added seven pieces of shared infrastructure — command bus, settings registry, the
action/shortcut layer (identity derived from the live `QAction`s rather than a second table, D-092,
so there is no `ui/action_registry.py`), overlay registry, feedback surface, string/a11y layer,
display pipeline — and wired the missing interaction behaviour onto them. **The executable plan was
`archive/plans/UX_FOUNDATIONS_PLAN.md`**, whose header records the two deliberate scope boundaries: WP-11 left the
four nested splitters as splitters rather than `QDockWidget`s, and WP-12 wrapped 106 of 166
user-facing literals, the remainder being f-strings `lupdate` cannot extract (`translatable_ratio`
measures it). Kickoff prompts are in PROMPTS.md §Phase 7; the binding rules are AGENTS.md
architecture rules 10–17 and DECISIONS D-087 … D-097.

**Phase 7's surfaces are now actually used everywhere (D-107).** The phase built five feedback
surfaces and wired the *new* subsystems onto them; the pre-Phase-7 ones kept their own machinery,
so the application shipped two of almost everything. That is closed: every background job goes
through `MainWindow._run_job`, `QMessageBox` is banned outside `ui/feedback/`, the notification
strip queues instead of overwriting, commands grey out with a reason instead of refusing a click,
and the accessibility sweep runs whenever widgets appear rather than once against an empty window.
Two numbers moved with it — translatable literals 67.6 % → 100 % of what `lupdate` can extract, and
the WP-12 figure quoted above (106 of 166) is superseded. Four new source-scanning tests make each
of those a gate rather than a convention; the second half of the phase's own exit criterion ("no
`QMessageBox` outside the presenter") had never been enforced and had drifted to nineteen call
sites while the suite stayed green.

**Alignment was rebuilt on branch `feat/ttl-alignment` (D-108).** The short version: residuals are
conditional on the pairing, so they cannot show a *wrong* pairing — a degenerate match reports a
smaller residual than a correct one. Acceptance now tests the match rate, an ambiguity margin
scored against the tolerance rather than against zero, and a plausible rate applied as a search
constraint. The model comes from the evidence and the span (`core/alignment.py`) and from which way
the wire ran (`core/triggers.py`), not from a dropdown. A mapping records how it was made
(`AlignmentMethod`, session schema v9), so a hand-typed offset can no longer be persisted as a
three-event fit. The session has one declared zero after NWB (`core/session_time.py`). The evidence
dialog gained a correspondence panel, coverage lanes, per-axis navigation, and stopped blocking the
window it asks the user to judge.

**Identity repair is implemented on `feat/identity-swaps` (D-141–D-145).** Accepted flips exchange declared lanes from a sample onward; the same edit program rebuilds affected cached channels and drives a single corrected pose CSV. Fix Identities shows one group and part at a time, with evidence-based candidate nodes and drag-to-accept. Accepted events appear in Data Streams and Changes, and beside their source; Changes can remove one undoably. View → Play original switches readers to the imported prediction for comparison and persists per session. The raw CSV and imported cache remain untouched. A swap-only source offers the edited pose copy without a retraining set.

**Tracker presentation is per source (D-147).** Routed 2D and 3D pose sources start with visual
overlays on and **Show plot** off. Their sidebar cards expose independent controls; the choices
are undoable and session-persisted. A 2D overlay remains camera-specific, while a 3D overlay
means the 3D view. Plotting a routed tracker never sends it through the loose-reader video overlay
path. Checked coordinates select complete landmarks in the visual view and become plot rows only
once **Show plot** is enabled.

**Vicon Nexus sessions load without CSV exports.** The Vicon C3D loader reads 3D marker frames,
uses the paired XCP video-camera calibration to project them into the associated AVI, and samples
the result on that video's frame grid. The session scanner pairs by camera device ID and reports
trials whose calibration or video match is missing or ambiguous. Projected points use the existing
camera-specific tracking overlay and its visibility controls.

**Physical props are merged into `main`** (`607c8af`; the plan's automated release gate passed on 2026-11-10, see Open items). Read
D-149, D-154–D-157 and D-162–D-166 before changing a prop; the plan is archived at
`archive/plans/PHYSICAL_PROPS_PLAN.md`. One Props inspector contains wheel placement/review,
clicked horizontal ladders, and editable geometry and motion binding for belts and balls. Wheel
placement starts from the selected kind's Add control. All four kinds use versioned `_prop.toml`
sidecars; old `.wheel.toml` files are ignored and untouched. Belt marks can follow an explicit
travel direction and bound displacement channel, or visual-only stereo clicks of the same mark
on each observed frame. Ball marks can follow four synchronized quaternion channels or three
named stereo surface landmarks at a reference and later frame. Channel motion resamples displayed
and reference presentation times through the current TimeMap and supports later-frame click checks.
Three or more saved channel checks that span motion can produce a non-mutating, residual-bearing
video proposal: a belt's reference distance and physical distance-per-reading, or a ball's fixed
sensor-axis correction. The user explicitly applies it as one undoable prop command; raw checks
remain saved and neither proposal changes geometry or source timing (D-227).
Visual motion uses the reference camera's displayed frame index, recomputes fits from raw clicks
under the current calibration, and never fills unobserved frames. Editing belt or ball geometry
retains those clicks and reports when the new path or sphere disagrees with them (D-162). A closed visual belt needs
explicit lap counts to claim signed travel. Channel check readings, clicks, and residuals are
saved; visual clicks are saved and their fit residuals are recomputed from current calibration.
Missing, gapped, or out-of-coverage readings leave channel motion unknown.
New treadmill belts use measured equal-radius roller centres, width and top direction; the top
and return runs are flat and the wrap arcs and material loop length are analytic (D-163).
Older point-path belts remain readable and editable. Camera and 3D overlays draw the measured
belt surface and ball wire mesh; short labels distinguish clicks from moving marks. A props-only
scene enables Fit View and its 3D status without needing XYZ tracking channels.
Ladders may declare side-rail or centre-beam support and tag irregular steps; **Save and click
next step** keeps clicking rung after rung (D-164). A regular run is extrapolated from the first
two clicked rungs and a rung count, with perspective from one view; clicked rungs replace the
dashed estimates. A belt is placed from four clicks — top corners in two calibrated cameras for
3D, or both hubs and the top above each in one camera — sized by the typed centre distance and
radius. A one-camera belt lives in that view's side plane only (D-165).
The inspector derives displayed 3D points from the prop’s saved effective camera projection and
the original clicks. Newly accepted calibrated props carry that projection in their own TOML,
including affine/TPS image corrections; reopening does not need the external calibration file
or two open cameras. A record made without calibrated cameras keeps its 2D clicks and declared
geometry; no camera projection is invented. A read failure offers Retry without
discarding the recording. A new ladder cannot replace an unread sidecar of the same name while
discovery is pending. Saved fit coordinates remain in the sidecar as inspectable history.

Every prop editor now exposes the same **Save** and **Remove** actions
(D-238), including explicit re-save controls for accepted ladders and wheels. Save can retry
a failed sidecar write without recording an empty undo command. Belt/ball geometry acceptance
shares one changed-record handler; unchanged geometry retries saving. Whole-prop removal
routes through `PropsApp.remove_prop`, cancels that prop's active click/check workflow, and
keeps undo and tombstone persistence. Wheel-specific verification/rotation cleanup remains in
the wheel controller. `MutationTarget.set_wheel` and `set_ladder` delegate to the generalized
`set_physical_prop` store/persistence path; step-level commands still retain only their inverse.
Unfinished clicks still need Save step / Done Labelling, or the explicitly named
Save step and fill between action. Sidecars remain separate from `.avv`.

Ladder spacing now has two current modes (D-239): first/last endpoint filling, including
one-point footholds, and extension from two neighbouring full rungs. The total includes both
anchors. `LadderPatternControls` shares seed selection/readiness with the controller, preserves
an unapplied count while clicks are collected, and names pending-step acceptance explicitly.
Changing a total preserves the accepted anchor ids after intermediate steps are added.
Generated guides stay outside the observed step list. With 3D anchors, camera guides project
evenly spaced 3D positions; image-only footholds remain evenly spaced 2D estimates. Prop record
version 3 stores the mode and self-contained projection context (D-245); only the current record format is supported, with no legacy reader
or migration. Save/Remove now appear once in a shared header and Wheel details follow the same
Saved selector. Removed kind-specific button aliases are not a supported UI API.

**Prop persistence and reload (D-245):** `PROP_VERSION` in `core/prop_file.py` is the only
current-format version authority. Versions 1/2, earlier extensions and future formats are
unsupported, reported per file and never migrated or rewritten. `core/prop_context.py` freezes
camera intrinsics, extrinsics, distortion, image corrections, source identities and the reference
camera’s raw placement time. SciPy 1.17 rejects a read-only rotvec buffer, so
`CameraModel.rotation_matrix()` copies only its three rotation coefficients before the SciPy
conversion; do not thaw the shared camera snapshot arrays. Camera and encoder paths use explicit TOML-relative references;
logical source ids stay logical. Moving the whole recording preserves those references. Dense
sensor samples and videos remain external recordings, not embedded in a prop TOML.

`ui/prop_context.py` captures accepted context before constructing an undo command and resolves
saved cameras independently of pane order. Geometry edits retain it; a first calibrated ladder
step can capture missing context in the same inverse command, without copying neighbouring steps.
A saved wheel needs its named reference camera open to name motion evidence; another camera’s
frame number is not substituted. With missing encoder data only the known placement frame is
drawn; the Wheel page explains its camera/channel dependencies. Overlay visibility remains an
explicit View → Overlays choice. Refitting/checking accepted geometry uses its saved cameras.

`PropsApp` pins each prop’s owner folder when accepted/adopted. A nested camera can find an
ancestor recording’s sidecar only when the saved source identity proves ownership. Discovery can
be retried after per-file errors and ignores obsolete source-set/session completions. A registered
`PropFileWriteWorker` drains `PropWriteQueue` itself, coalescing pending revisions and preserving
ownership without UI callbacks; closing cannot strand an ordinary pending edit behind a completed
write. Discovery waits for that folder’s pending writes on its worker. Shutdown retains the jobs
manager’s bounded wait for stalled filesystems. Only completed latest revisions report success;
old-session completions stay silent. Never advance this queue from a GUI callback again.

**Prop labels across cameras:** a camera canvas receives its own presented frame's
master timestamp, which may precede the reference camera's current frame. Wheel
placement, saved wheel reference/rotation evidence, and belt/ball visual observations
select their shared reference frame at `window.clock.state.t`; wheel and channel-bound
belt/ball motion sampling and click-frame checks retain each camera's own presentation
time. Never
resolve the reference frame from another camera's exposure: it hides labels in later
panes and can show them one frame late. Prop-only canvases also request a repaint on
presented-frame changes, even when no tracking or wheel overlay is loaded. `PropsApp.refresh`
installs their source only while non-wheel props or a placement draft exist, so empty
sessions keep the no-overlay repaint fast path (D-240).

Two product laws govern that phase and outrank convention:

- **Law 1 — never block, always inform.** Opening a file is never refused or gated. The user is
  told when the *document* is dirty (unsaved changes) and when the *data* is dirty (gaps, NaN runs,
  missing metadata, unverified alignment). No modal "save your changes?" before Open, drop, Open
  Recent, or quit — quitting writes a recovery snapshot unconditionally (D-088, D-089).
- **Law 2 — nothing is drawn over video that the user cannot turn off.** Every overlay is a
  registered layer with a checkbox in View → Overlays, plugin overlays included (D-090).

### Done (Phase 4)
- Session save/load `.avv` (current schema v15, adding `plot_view_mode`, `pinned_channels`, `reprojection_markers`, and `prop_tracking`; I/O and dict-parsing helpers in `core/session_io.py`; large exact mappings in `<session>_avv_sync/`), autosave 2 min, recent files, relink dialog
- File → Reset Session (also Sources → Open Files) cancels pending loads and clears the current workspace without
  modifying recordings, their cache, or a saved `.avv` file.
- File → Cache: Delete Cache for This Trial / Delete All Cache / Trim Cache / Show Cache Folder
  (`ui/controllers/cache_controller.py`, D-160, D-199). Deletion closes and restores a loaded
  trial, still dirty if it was. Trimming protects the loaded trial and leaves it open.
- Transport: unified `QLineEdit` 110px minimum, `HH:MM:SS.fff`, `_time_editing` guard
- Theme: System/Dark/Light radio group in View menu; Ctrl+T cycles; System retains the platform
  style, palette, accent, and font, and follows Qt-reported palette changes while open. Explicit
  Dark/Light use the same platform accent with readable application surfaces. Themes are
  palette/font-only: they must not alter seek-bar geometry or semantics, plot range/follow state,
  splitter/scrollbar behavior, playback, shortcuts, or layout state.
- Font size: View → Font Size offers System, Small, Medium, Large, and Extra large; each non-System choice is a
  persisted scale relative to the platform application font and applies to already-open controls.
  Fixed-width readouts retain their monospaced family while inheriting that scale.
- Video/channel visibility checkboxes (hide without unloading)
- A/B loop + region stats in ReadoutPanel
- Annotations (point + range markers, M key, CSV export)
- Per-camera 3D-to-2D reprojected pose skeleton overlay (`tracking.reprojection_skeleton`, synced with
  `Tracking3DPane`'s active edges; solo-white skeleton when one family is shown, white vs dashed pastel
  sky-blue skeletons when raw 2D and 3D reprojection are shown together while markers keep
  `ui/tracking_colors.py`), undoable per-view marker subset picker (`Edit → Pick Reprojection Markers…`,
  `core/reprojection_selection.py`, `ui/reprojection_markers_dialog.py`), and drop-in `*_reprojected.csv`
  export via `File → Export Changes…` / `Exports` (`core/reprojected_pose_export.py`,
  `engine/reprojected_pose_job.py`, `ui/reprojected_pose_export.py`, D-255)
- Frame-matched 3D (`*_prop_3d.csv`) and per-camera 2D (`*_prop_2d.csv`) physical-prop trajectory CSV
  exports (`Wheel`, `Ladder`, `BeltProp`, `BallProp`), undoable landmark/target/derived-channel picker
  (`Edit → Pick Prop Tracking Features…`, `core/prop_tracking_selection.py`, `ui/prop_tracking_dialog.py`),
  live derived kinematic channel plotting (`DerivedPropChannelsWorker`), and direct 1-to-1 frame-matched
  re-import via `AOLEksLoader` and `TrackingLoader` (`core/prop_tracking_eval.py`,
  `core/prop_tracking_export.py`, `engine/prop_tracking_job.py`, `ui/prop_tracking_export.py`, D-256)
- Keyboard shortcuts dialog (`?` key)
- Snapshot / data slice / video clip export
- Stimulus-grid MP4 export: select a sensor rising threshold and event window, review events on a
  decimated timeline, then compare camera rows across up to twelve event columns above one shared,
  event-aligned signal trace and relative-time ruler. One-pixel seams join the video tiles; camera
  names and event labels stay outside the tiles, with no per-frame badge. The trace uses
  bounded pyramid queries of the selected channel on the export worker, preserving its accepted
  TimeMap and gaps. Export snapshots accepted camera mappings and display levels, and runs as a
  registered background job. Base output cadence and playback speed are separate: the dialog
  offers the player's rate presets plus a precise custom rate and previews output duration.
  Export merges mapped camera-change candidates with cursor ticks into one rate-capped, variable-
  timestamp MP4. The dialog defaults to 10 composite frames per second; transitions between
  output timestamps are sampled rather than all encoded. Slow motion retains transitions when
  they fit the selected output rate. The encoder writes explicit packet durations so the last frame
  ends at the selected window. Static labels and TTL envelopes are rendered once per export; the
  moving cursor and camera tiles change per output frame. Frame-number badges are omitted. The grid
  uses an ultrafast H.264 encoder preset to favor export speed. The composite is still resized,
  lossy H.264.
  The worker atomically replaces an existing MP4 after encoding; its finished signal identifies
  replacements so the UI tells users to reopen a player that may still hold the previous file.
  Cancelled or failed publishes leave the previous file intact. The app-driven demo checks the
  success notification, so an existing output can no longer mask a failed export.
  The reproducible screenshots and default two-second MP4 come from the app's
  File export action, driven by `tools/generate_stimulus_grid_demo.py`:
  three synthetic camera angles on a muted gray scene with movement and a transient off-white point
  only near each TTL trigger.
- `TimeMap.copy()` preserves affine drift anchors and accepted exact timestamp mappings in worker
  snapshots.
- Import wizard (CSV format/TZ/sentinel/euro-decimal) + proxy worker
- `plot_pane.reset_zoom()` method exists
- Plots share one master-time page and continuous **Time span** control (`ms` / `s` / `min` / `h`),
  with lossless unit conversion, logarithmic slider mapping, coalesced drag updates, and normal
  Tab/Enter focus. Paused and approximate scrubs use complete-page **Review**; live playback uses
  clear/restart **Scope** (the sole live presentation shown in the UI since D-057; unit-tested
  retained-page **Sweep** internals remain in `plot_sweep.py`). The pyramid is
  queried only at page changes, coalesced span changes, or quantized-density resize changes; hidden
  rows are not queried. One bottom master-time axis, per-channel fixed name/unit/range gutters,
  bounded min/max envelope, close-to-sidebar visibility path, stable Fit/Auto/Manual Y modes,
  native vertical scrolling, and retained current+previous sweep pages preserve dense-data clarity.

### Done (Phase 4 UX / loader fixes)
- **Live scrubbing coalescing**: During slider drag `Player.seek(exact=False)` coalesces in-flight keyframe seeks — if a seek is already dispatched, the newest target is held in `_pending_scrub_t` and flushed in `_on_tick` as soon as `SeekGroup.is_settled()`. Plot cursor and readout panel update every drag event. Exact seek fires on release as before.
- **No decoder-global freeze**: `MasterClock` advances on every active playback tick even if one
  pane is still decoding. That pane shows an older frame for a tick and rejoins independently; it
  cannot stop plots, transport, readout, 3D, or healthy videos. Frame requests and OSD updates
  retain only the newest pending value instead of building an unbounded queue.
- **Persistent visibility**: unchecked videos and plot rows stay hidden through resize,
  grid/fullscreen relayout, and sweep refresh. Hidden videos stay loaded but are paused and excluded
  from seek/drift work; hidden plot rows are excluded from pyramid and overlay refreshes.
- **Frame-trigger exact interaction**: after exact-index alignment, release-of-scrub, pause, and
  frame-step snap to the first active accepted trigger clock. Every pane maps that master trigger
  through its own `TimeMap`; playback applies the local piecewise slope and frame-aware drift
  tolerance. Frame stepping uses the cached presentation index immediately—no fixed-delay timer.
- **Fast timestamp index + truthful OSD**: `VideoStandardLoader` probes presentation timestamps
  off-thread once and stores them in the content-hash-validated video sidecar. Reopens mmap the
  index. Timestamp intervals—not a container CFR declaration—decide CFR/VFR. The video pane shows
  nominal CFR, measured/VFR range and current rate, codec, and file size below its time readout.
- **Exact seek dispatch (D-075)**: `SeekGroup` hands each pane a source time; the pane's decode
  thread resolves it to a frame index and decodes. Every seek is exact — there is no keyframe mode
  to trade accuracy for speed, because the frame containing `t` costs a few milliseconds when it is
  near where the decoder already is. Golden tests decode the frame-index strip out of the pixels the
  pane actually painted, which is the only definitive frame-accuracy evidence; there is no retry
  loop, because the buffer is replaced in the same slot that clears `is_seeking`. Every seek carries
  a request id that `frame_ready` echoes, and only the newest id clears `is_seeking` (D-084) — a
  pane issues a seek of its own on open, so without the id that first frame answered for whatever
  seek arrived next. Fixture seeks use
  a timestamp *inside* the known decoded-frame interval — a quarter-frame past its start — never a
  boundary, where an off-by-one reader would look correct.
- **One rendering path everywhere**: headless or not, Windows, macOS, and Linux all decode to a
  `QImage` and blit it. `tests/test_ci_platform_config.py` parses `video_pane.py` and fails if a
  `sys.platform` read, an `mpv` import, or a `QOpenGLWidget` import reappears.
- **In-process media runtime and demo launch (D-075)**: Decoding (`engine/pyav_reader.py`),
  metadata and timestamp probing (`core/video_probe.py`), proxy generation (`engine/proxy.py`),
  clip trimming (`engine/export.py`), stimulus-grid encoding (`engine/stimulus_grid.py`), and
  `avialsync demo` video synthesis (`demo.py`) all run in-process against the FFmpeg bundled inside
  PyAV's wheels. No external `ffmpeg`, `ffprobe`, or `libmpv` binary is staged in installers or
  required after `pip install avialsync` (only the build-time test fixture generator
  `tools/make_fixtures.py` invokes `ffmpeg`). `tools/launch_demo.py` delegates to `avialsync demo`
  so the two paths cannot drift. `avialsync demo` generates the full three-CFR plus one-VFR camera
  demo under the platform application-data folder and serially imports its sensor, dense ephys/TTL,
  and tracking tables through the normal asynchronous source paths. Generation runs in
  `DemoGenerationWorker`, with a non-modal progress/log window, cancellation, and explicit reuse of
  already-created files; the update endpoint is an explicit Qt `@Slot(int, str)` and final loading
  is queued on the UI event loop. The prohibition on an in-app binary downloader still stands
  (D-014): wheels and installers carry their runtime directly.
- **Video pane shutdown**: `MainWindow.closeEvent()` calls `Player.stop()` and then
  `VideoGrid.shutdown()` before Qt destroys child widgets. This removes the precise 60 Hz timer and
  closes every `VideoPane`, which stops its decode thread and closes its reader on the thread that
  opened it. Never rely on QWidget destruction or Python garbage collection to stop a decode thread.
- **Frame-indexed sources (D-019, D-137)**: `TimeSeriesSource.is_frame_indexed()` added (default False). `TrackingLoader` overrides to True. Frame rate is never asked for — `import_controller.frame_rate_for_tracking` derives it from the declared overlay camera, else the single/agreeing loaded cameras; anything else imports provisionally at 30 fps with the "Frame rate assumed" badge and rebinds per-source when its camera loads — or, if its first import has not landed yet, when it does (D-214; rebinding earlier imported it twice). `_video_fps` holds the *measured* rate, not the container's claim.
- **NeoLoader.can_open tightening**: `SUPPORTED_EXTENSIONS` whitelist added; `can_open` returns 0.0 immediately for any file not in the whitelist. Never claims `.csv` or acts as a fallback for unknown files.

### Done — Inspection Layer (A–K, D-020)
- **Source Properties** (A/B): VideoPropertiesPanel (container, codec, profile/pix_fmt,
  resolution, nominal fps, measured fps, frame count, duration, GOP, decode mode, file size);
  SensorPropertiesPanel (channels + units, declared/measured rate, sample count, duration,
  dtype, file size, cache status, gap/NaN/sentinel counts, timestamp format/tz).
  Collapsible section inside existing VideoInfoWidget / SensorInfoWidget — extend, not parallel.
- **Load Provenance** (B): loader_id + import_config stored in SourceInspection; persisted to
  session schema v2; shown in properties panel.
- **Sync Provenance** (C): metadata start_time and clock drift surfaced in VideoPropertiesPanel
  (set_drift() API); offsets_panel.py left as stub — offset editing stays in
  VideoInfoWidget.offset_spin (one place only); no duplicate offset UI.
- **Precision Readouts** (D): ReadoutPanel shows per-channel value + unit + sample index;
  per-camera frame number and media timestamp below video rows.
- **Delta Measurement** (E): PlotPane measure markers (right-click Set Measure A/Set Measure B);
  measure_changed(t_a, t_b) signal; ReadoutPanel shows Δ section with Δt, Δvalue per channel,
  frames-between per camera. A/B loop in Transport remains loop-only.
- **Time Display Modes** (F): TimeDisplayMode enum (RELATIVE/UTC/LOCAL_TOD);
  format_time() in ui/time_format.py; toggle in View menu; persisted in QSettings; all
  time-displaying widgets subscribe to MainWindow.time_mode_changed(mode).
- **Import Report** (G): ImportWorker emits SourceInspection with ImportReport (rows_parsed,
  rows_dropped, gap_count, nan_count, sentinel_count); session schema v2; Report… button →
  ImportReportDialog.
- **Integrity Surfacing** (H): IntegrityFlags (vfr, fps_mismatch, has_gaps, drift_nonzero,
  fps_provisional); WarningBadge on VideoInfoWidget/SensorInfoWidget headers; gap markers
  (InfiniteLine objects) on existing per-channel coverage_region in PlotPane.
- **Units Everywhere** (I): SensorInfoWidget channel list shows `name (unit)`; ReadoutPanel
  _ChannelReadout.set_value(v, unit) appends unit string; VideoInfoWidget shows "fps" / "s" / "MB".
- **Copy as Text** (J): as_plain_text() + "Copy as text" QPushButton on VideoPropertiesPanel,
  SensorPropertiesPanel, ImportReportDialog.
- **Demo Data** (K): extended generate_demo_data.py produces camera_vfr.mp4 (dropped frames),
  sensors_gaps.csv (gaps/NaN/sentinel), pose.csv (DLC), camera_2.mp4 with +1.234 s offset,
  non-zero drift on camera_3; launch_demo.py loads them in D-019 rebind-triggering order.

### Implemented — TTL/event synchronization baseline (D-026)

**Alignment workflow and small-screen review (D-241, 2026-10-16).** The non-modal
`SyncWizard` delegates field construction to `ui/sync_fields.py`, contextual scrollable
layout to `ui/sync_form.py`, observation capture to `ui/sync_landmarks.py`, and verification,
live-context validation and report export to `ui/sync_review.py`. Settings scroll; status and
accept/cancel remain outside the scroll area. Evidence views are tabs with numerical X-domain
sharing (never pyqtgraph's screen-coordinate X link across hidden tabs). Source status text is
derived by `ui/sync_status.py`, including imaging cards.

`core/landmark_alignment.py::fit_landmarks` fits explicit correspondences: one pair is a shift,
two a rate without validation, additional pairs provide residuals. Only these explicitly paired
observations can relate independent video axes; ordinary PTS still cannot be reference evidence.
`SyncProposal.applicable` permits explicitly unvalidated sparse observations without making
them `acceptable` on fitted evidence. `SyncWorker` honors sampled/event input in forced exact
mode and records source settings and timestamp resolution; immutable specs and explicit-pair
preparation live in `engine/sync_evidence.py` (re-exported by `sync_worker` for compatibility).
Sampled 100 Hz TTL cannot claim 1 ms
precision. Native trigger CSV also carries resolution/incomplete-pulse facts through
`TriggerTrainResult`; optional reader methods preserve other providers' compatibility.

Manual correction uses `TimeMap.adjust_mapping`; setters and `set_mapping` retain their explicit
replacement behavior. Two scalar corrections compose before immutable exact-array lookup, so
nudging never copies a million frame pairs per undo step. Copy/export/session restore preserve
the original offset/rate anchors. `ui/sync_lifecycle.py` owns live mapping lookup, restoration,
coverage and recursive dependency invalidation. Undo carries only changed evidence annotations,
sharing their arrays. Clock lookup also recognizes live plot readers before their source cards
register. Accepted replacements invalidate dependents too. Source-card offset is
positive for earlier placement; menu nudge directions agree, and measured local frame intervals
take precedence over average fps.

`engine/sync_report.py` exports proposals or accepted records on registered jobs through atomic
artifact publication. It distinguishes complete proposal evidence from the bounded match sample
saved in a session, includes evaluated mappings, and never certifies unmeasured hardware latency.
Tests: `test_sync_popup_workflow`, `test_alignment_adjustment`, `test_sync_lifecycle`,
`test_landmark_alignment`, `test_sync_workflow_integration`; benchmarks in `test_bench_sync`.

**Simplified alignment setup (D-242, 2026-10-16).** Recording choices precede the input method.
`ui/sync_choices.py` owns display labels, duplicate-filename context, method suggestions and
setup guidance; identities and evidence semantics are unchanged. `ui/sync_layout.py` reparents
the same setup/result pages into full-height Settings/Results tabs on narrow displays or a
horizontal splitter on wide displays. Font changes reconsider the layout without rebuilding
plots. Preview and Apply share the fixed footer; only one is primary/visible. Result text names
the recording and movement, detailed diagnostics have their own expansion, verification is a
Check alignment menu and report export is in the result overflow.

Manual setup begins with offset; a collapsed drift control retains its value and displays a
summary. `ui/sync_preferences.py` uses hidden schema entries for window size and expansions;
`SessionRuntimeState.alignment_selection` holds generation-scoped source/method choices only.
Neither store holds a proposal, event pairs, thresholds or strobe declarations. A session
generation change rejects the old dialog too, even when the same paths return. Return on the
dialog cannot accept an arriving result; Preview/Apply require focused activation or a click.
Trap: Preview is added to the button box with `AcceptRole` so it occupies Apply's slot on every
platform layout, so Apply's own `clicked` (not `QDialogButtonBox.accepted`) calls `accept()`.
Reconnecting `accepted` would make Preview apply. Threshold rows hide their container when no row
applies, and the drift control is a flat chevron disclosure, not a second primary-looking button.
`tests/test_sync_simplification.py` covers these behaviors. The earlier scroll regression now
asserts reachability rather than requiring overflow when full-height settings already fit.

- Scope: visual alignment of independently-clocked cameras, sensors, electrodes, and tracking
  data. Acquisition and built-in scientific analysis are out of scope; lab-specific semantics are
  plugin-owned.
- Core preserves raw timestamps and models raw events, matched pairs, affine offset/drift,
  residuals, and accepted session provenance. It remains headless.
- `SyncWizard` lets the user choose reference evidence (a TTL channel or a declared trigger train)
  and a target (a video, a sensor, or a trigger file), preview the mapping, then explicitly accept
  it. Never silently alter a `TimeMap`.
- `SyncWorker` extracts chunks off the UI thread; matching is deterministic. Unit/Qt coverage includes
  chunk boundaries, drift, missing/spurious/ambiguous pulses, session round-trip, and acceptance.
  `test_bench_sync.py` gates a 10,000-event preview at ≤250 ms locally; GitHub Actions checks the
  representative workload for correctness only and uses no timing multiplier.
- Follow-up: native plugin event providers remain separate API work; manual offset/drift fallback is
  available in the Sync Wizard.

**Sync evidence hardening (D-201).** Video PTS are local time axes, never a frame strobe, and
Without explicit visual pairs, `SyncWorker` refuses a video as the *reference*: two equal-rate cameras have
identical timestamps whatever their true starts. Exact mapping needs a recorded exposure strobe
declared for that camera, with complete pulses, no index offset, equal counts and agreeing
intervals (a drop hidden by an extra pulse fails the intervals); `auto` tries it first, because
a regular frame train is exactly what makes the affine search ambiguous. Each reference carries
its clock's accepted `TimeMap`, so the fit runs in master time; matches keep `raw_reference_time`
and the proposal its `reference_clock_id`. `extract_pulses` treats gaps, non-finite values and the
recording's start as unknown: a pulse with an edge there is excluded and counted
(`excluded_incomplete_count`), and any exclusion refuses exact indices. Trigger-file strobes pass
their unfinished final pulse through `EventEvidenceSpec.incomplete_indices`. The search tolerance
finds pairs; `core/sync.with_precision` then judges the worst residual, the largest unsupported
interval and the target-side extrapolation (over a sensor's whole recording, not just its
pulses) against `precision_requirement`, at `MAX_PLAUSIBLE_DRIFT_MS_PER_HOUR` of wander per
unsupported second. Piecewise fits are judged by leave-one-out knot error. Unverified fits stay
applicable; `precision_requirement == 0` means "not assessed" (pre-D-201 records). Videos,
sensors and trigger files are placed by `ui/sync_acceptance.install_sync_mapping`, for accept,
undo and redo alike; a reopened sensor gets its piecewise arrays back (`take_pending_exact_mapping`).
Plot pages come from `engine/plot_page_worker.py` on the rows' own readers (`PyramidReader` is
thread-safe for that), coalesce, install whole, and hold stale rows at their true times
(`ChannelPlot.page_t0`); page jobs are registered with `announce_after_s=0.5`. A span change is
one paint (`_configure_shared_x_range` runs `scene.prepareForPaint()`), rows draw two grid levels,
hidden top/right axes have no auto SI prefix, and rows more than half a viewport off screen hide
their ViewBox child group (`plot_row.cull_offscreen_rows`); `PlotPane.every_row_drawn()` lifts
that for a snapshot. Cursor ticks defer culled graphics; the culler accepts an
optional `phase` and restores it from the same SweepWindowControl before a
scroll or snapshot reveals rows (D-235), including collapsed-gap time.
A sensor target is thresholded at its own midpoint unless the wizard's
target threshold is typed. Any evidence change discards a preview, and `SyncWizard.target_id`
comes from the proposal; the menu and the wizard share `sync_acceptance.has_alignment_evidence`. The evidence view
draws `prepare_display_summary` (worst residual per run, equal-rank rejects, full span).
`PreparedExactMapping` validates and freezes exact arrays on the worker; `adopt` installs those
exact buffers by identity everywhere after, including a session reopened from its sidecar.
Video clip export trims each camera at its own clock's A/B times, which it never did before.
Fixture: `tools/make_fixtures.generate_sync_ground_truth`.

### Open items
- **Delivered: Phase 9 interface design** — `archive/plans/INTERFACE_DESIGN_PLAN.md`; the TESTING.md
  §6 manual check on field data is open (BLUEPRINT.md).
  DS-0 isolated screenshots and fixed theme status/gutter defects; DS-1 made repeated buttons
  action-backed and widened the translation gate (D-167). DS-2 adds shared control roles,
  font-scaled spacing, and original palette-aware SVG glyphs (D-168, D-169). DS-3 joins the plot
  controls and time span, moves loop and rate controls beside Play, puts application status in the
  status bar, and paints cached evidence under the scrub handle (D-170). DS-4 gives Data Streams
  font-scaled lanes with an adjustable visible-row cap, vertical scrolling, and elided labels
  with full-text hover (D-171). DS-6 replaces the inspector tabs with a vertically scrolling icon
  and label rail and moves Tasks to a status-bar popover (D-172). DS-10 shows every number with
  a full stop and no digit grouping, whatever the operating system's locale (D-173). DS-5 gives
  each camera a one-line header with an eliding name, a `chrome_rects()` contract for overlay
  labels, glyph Snapshot/Fit/Fullscreen buttons on their actions, and picture-shaped panes for
  one or two cameras (D-174). DS-7 compacts the source cards: offset and drift behind a Timing
  disclosure, one overflow per card, a split Open button, and Reset Session apart (D-175). DS-8
  puts wheel, ladder/belt/ball, identity review and alignment on one `StepPanel`, labels the props
  header, and gives every inspector page an `EmptyNote` (D-176). DS-9 reveals row tools on
  hover or focus, adds Hide to the row menu, lightens rules and grid, defaults rows to Compact,
  and records the gutter as each trace's non-colour identifier (D-177). DS-11 decides against a
  main toolbar and puts Align → Synchronize as a glyph beside Open (D-178). DS-12 makes the
  plots, lanes, video panes and 3D view describe themselves to assistive technology on query
  (D-179). DS-13 adds Help → First Session Tutorial and Learn more links from step panels, all
  built on `[project.urls]` through `about.docs_url`. DS-14 makes the inspector a dock with
  saved state and a one-time migration; the workspace column keeps its splitters (D-180). Follow-up
  (D-181): every open command is a visible full-width button again, plot gutters show name and unit
  only, glyph buttons are flat push buttons throughout (`ui/menu_button.MenuGlyphButton` opens a
  menu without the platform's arrow), and the Props editor sizes to the page on show. D-182: the
  workspace column scrolls when the window is shorter than it, so 640x480 holds at any font.
  D-183: the overlay names resolution and bit depth and wraps instead of clipping; the properties
  dialog leads with the source's properties and always opens. D-184: clock drift is
  `drift_ms_per_hour` everywhere -- core, sessions (schema 12), fits, fields and text -- with
  `core/drift.py` the one place that reads an older file's per-million rate. D-185: rates read at
  one decimal (two where tenths hide 29.97), master times at ms. D-186: each loader's declared
  channel units ride `SourceInspection.channel_units` to the plot gutter and Values panel;
  `inspection.units()` merges import-wizard units over them, and an older cache is back-filled once.
  D-187: `core.source.display_unit` gives every source one spelling (uV → µV, dimensionless →
  none); neo's unit is never guessed; the plot pane keeps units for rows built after they arrive.
- **P4.6 plot review/sweep UX refinement — core implementation complete; certification remains
  (D-044):** `archive/plans/PLOT_UX_PLAN.md` remains the canonical contract. Review/Sweep/Scope, the shared
  continuous time-span control, master navigator viewport drag, one bottom axis and channel gutters,
  fit/auto/manual Y control, compact inspector tabs, native focus, and compatibility action proxies
  are implemented and covered by focused offscreen tests. The remaining release certification is the
  full representative 4/32/128-channel performance and three-platform manual field-data checklist;
  do not claim the latency budgets without those measurements.
- **P3.5 measurements still open.** The populated 4/32/128-channel performance
  certification, peak-RSS and second-open-latency numbers for a 1 GB / 180 M-sample import, and
  decoder-settle-plus-rendered-frame latency are not yet recorded. Existing microbenchmarks are
  baselines, not freeze-free certification. Do not claim the BLUEPRINT latency budgets without
  those runs on a real mid-spec machine.
- **D-200 cache and UI handoff.** Import previews read at most 64 KiB in a registered job;
  stimulus-grid overviews, pose export frame mapping, retraining labels, and launch recovery reads
  run on workers. Legacy warm imports check every pyramid header and sampled content before reuse;
  new manifests record exact derived-file size and mtime for the bounded fast path. The warm-cache
  benchmark passes the manifest's `array_mtimes` alongside sizes and fingerprints and asserts
  validation succeeds; keep it aligned with `ImportWorker._arrays_intact` when that signature
  changes. A running reader pin blocks replacement or cache removal, which reports "in use" for
  retry. Separately streamed, identical long timestamp
  grids share a cache file so the 3D pane recognizes them without comparing arrays on the UI thread.
  Exact `TimeMap.copy()` snapshots share immutable evidence arrays rather than copying large mappings.
  The 3D pose setup job opens XYZ arrays, samples trajectories, and infers skeletons for every
  vertical-axis choice off the UI thread; only the newest selection is installed.
- **P2 maintainability — composition still in progress.** `ui/main_window.py` is ~2 280
  lines (2 302 ceiling after WINDOW_COMPOSITION_PLAN Stage A: 3 893 → 3 440 in the engineering hardening,
  3 440 → 2 302 in Stage A, with no function over 60 lines; see the plan's Stage A outcome). Keyboard actions/focus
  policy, feedback presentation, and workspace geometry have bounded components with explicit
  widget/state/callback inputs (D-232). File, Edit, Align, View, and Help menus live
  in `ui/menus/`, with labels still owned by their live actions. Wheel, video-load, import, and
  session runtime fields have typed state objects; rig path helpers take a narrow context.
  `tests/test_controller_boundaries.py` freezes private window accesses and oversized modules at
  their current ceilings, checks new functions, and rejects controller import cycles. The target
  is under 1 000 lines for `main_window.py` (D-148); remaining window coupling is tracked as debt.
- **Still open — the scripted heartbeat test.** No test drives the full
  open → play → scrub → resize → theme-switch sequence with real paint events. Judged not worth
  it: `ui/ui_heartbeat.py` already monitors every real session on real hardware, which a fixture
  run cannot match, and the distribution assertions now cover the tail it would have caught. A
  scripted-interaction test here would be the flakiest thing in the suite. Revisit only if a
  stall is reported that the runtime heartbeat did not catch.
- **Still open — absolute UI budgets are unverified.** The tail assertions bound p95 and the
  worst callback *relative to the median*, deliberately, so they survive a loaded CI runner. They
  do not prove AGENTS' ≤8 ms target. Measured on a settled 32-channel window (macOS, offscreen):
  ticks 0.01/0.02/2.6 ms p50/p95/max, visibility 9.2/20.1/21.5, scrub 29.2/32.8/49.0, resize
  48.0/86.8/90.1. Scrub and resize exceed the 30 ms ceiling under an adversarial loop that
  defeats `_PANE_RESIZE_COALESCE_MS`; whether that reflects real interaction is unmeasured and
  needs the field checklist to settle.
- Physical props: merged into `main` (`607c8af`); its release gate
  (`archive/plans/PHYSICAL_PROPS_PLAN.md` §4 slice 6) passed its automated part on 2026-11-10
  at `a331078`: full suite, Ruff, both mypy commands, docs, benchmarks, and the golden sync and
  conformance tests. Its in-app acceptance examples wait on the field-data smoke check.
- Shipped translations: the machinery and 100 % wrapping of direct literals exist, and since D-247
  a catalogue built with `lupdate` actually applies. No `.qm` catalogue ships yet; the remaining
  gaps (indirect keys, plurals, language-independent shortcut ids, packaging) are
  `archive/plans/TRANSLATIONS_PLAN.md` (parked, not scheduled). Trap: `tr()` must look up the context `lupdate` writes for a bare
  `tr("...")` -- the empty one -- or every catalogue silently matches nothing.
- Native synchronization plugin API (D-026).

### Done (P3.5 performance/accurate-streaming hardening — audit 2026-07-29, closed 2026-07-30)
- **P0 accuracy — done.** Plot envelopes render pyramid min/max; raw gap evidence is OR-reduced
  into every coarser level; CSV enforces an explicit timestamp schema with cross-chunk
  chronology/duplicate validation and the wizard timezone. Every time-series source now has a
  `TimeMap` (D-045): `MappedChannelReader` presents cached channels on the master clock, session
  schema v6 persists sensor `offset` and drift (`drift_ms_per_hour` since schema 12, D-184), and the sidebar offers the same offset/drift
  controls video already had. Re-aligning a source is a redraw, never a re-import.
- **P0 streaming — done.** `ChannelStage` stages parser chunks to disk and materialises once, so
  peak import memory is one chunk per channel instead of the whole recording. `NeoLoader` reads
  blocks lazily and slices per batch. Gap *locations* are capped at 10 000 as display evidence
  while `gap_count` stays exact.
- **P0 UI freeze — done.** Region statistics, CSV/Parquet export, PNG encoding, ffmpeg clipping,
  and now session save/load/autosave and annotation export all run on workers (D-046). A Qt
  heartbeat test fails if the event loop stalls during a one-million-pair session write. The
  close-time autosave is deliberately synchronous — the window is being destroyed.
- **P1 identity — done.** `ChannelKey(source_id, channel_id)` keys plots, readouts, units,
  visibility, region statistics, and export (D-045). CSV export labels each block with its source;
  Parquet is long-form and never assumes a shared time axis.
- **P1 hot path — done.** Authoritative time stays at 60 Hz; readout/pose presentation is
  rate-limited to 20 Hz and skipped when hidden; timeline evidence lanes are indexed by time so
  paint and hover scale with pixels, not event count (D-047).
- **P1 loading — done.** Video metadata probes run bounded-parallel (3 at a time) while native
  pane construction stays serialized and in request order, preserving D-040 (D-048).
- **P1 cache durability — done.** Cache commits retain the previous valid sidecar until the
  replacement is installed and recover an interrupted backup on the next validity check.
- Closed 2026-08-03: plugin load errors are collected and shown in Diagnostics; the
  `benchmark.stats` guard, the `.gitignore` entry, and the `ui/theme.py` subprocess note all
  landed; `tests/test_workload_responsiveness.py` gained per-callback distribution assertions.
- Superseded, not skipped: the plan's `PyramidBuilder.append`/`finalize` never landed because the
  bounded-memory problem was solved at the importer layer instead (disk staging plus
  `materialize()`, pinned by `tests/test_import_streaming.py`). Do not re-open it.

### Done (Phase 5 packaging, docs, and plugin surfaces)
- P5.2 release packaging: CI already builds a media-free one-directory artifact on every OS; the
  tag-only release workflow runs its cross-platform quality matrix, then smoke-tests the built
  wheel in a clean environment before building release-media installers. OIDC PyPI publishing
  starts only after every installer passes, and the GitHub Release is created last. The AppImage
  tool URL and checksum are pinned in the reviewed workflow, not set as repository variables.
  The PR and tag quality matrices share the same 3-OS × 2-Python headless test command, fixture
  determinism check, an explicit ffmpeg dependency for fixture encoding, and a 60-second per-test
  watchdog. No video library is installed on any platform any more; only the
  platform-native package-manager commands remain intentionally different. A tag workflow first
  proves its commit is reachable from `main`; side-branch or detached tags cannot build or publish.
  The Ubuntu 24.04 AppImage build installs `libfuse2t64` because the pinned AppImageTool requires
  the `libfuse.so.2` ABI; never substitute the obsolete `fuse` package. The AppDir stages the
  reviewed `avialsync.png` icon named by its desktop entry; AppImageTool rejects an undeclared or
  missing desktop icon. `assets/avial_sync.png` is the canonical source; the generator transparently
  center-pads non-square artwork rather than stretching or cropping it. Regenerate
  Linux PNG, Windows ICO, macOS ICNS, and runtime PNG assets with `tools/generate_icons.py`.
  The AppDir also includes its required `.DirIcon` symlink and runs `desktop-file-validate` before
  AppImageTool, so malformed desktop metadata fails before artifact construction.
- P5.3 Read the Docs deployment: CI and Read the Docs both build the pinned Ubuntu 24.04 / Python
  3.12 documentation environment with warnings as errors. Read the Docs builds through its GitHub
  App: `latest` on every push to `main`, `stable` on each version tag. The release workflow does not
  call Read the Docs and needs no documentation credential. The 2026-08-27 owner move disconnected
  the app and no build ran until 2026-10-07, when it was given access to the repository again.
- Session/folder plugin API — **done 2026-08-03 (D-068)**. `SessionSource` in `core/source.py`,
  published under the `avialsync.sessions` entry-point group and also discovered from drop-in plugin
  directories. `engine/drop_worker.py` holds no format knowledge; AOL moved wholesale into
  `loaders/aol_session_loader.AOLSessionSource` as its first implementation. Formats also name
  themselves for the import dialog (`display_name`/`display_aliases`), so the UI has no format
  table. Do not reintroduce a format name into `engine/` or `ui/`.
- **Windows: intermittent native fault around libmpv client lifetime — CLOSED by removal (D-075).**
  Two faults were chased for weeks on `windows-2022`: an access violation inside python-mpv's
  `_enqueue_exceptions`, and a hang in `MPV.__init__` at `_event_thread.start()`. Neither was ever
  attributed — the best lead was that python-mpv routes *every* public attribute assignment into
  libmpv, so `client.pause = True` is a cross-thread call into the core, and libmpv's event thread
  sat in `_event_generator` while another thread was inside `_set_property`.
  There is no libmpv, no ctypes binding, and no foreign event thread any more. A pane owns an
  ordinary `QThread` that it starts and stops itself. The class of fault is gone rather than fixed,
  which is worth stating plainly: nobody found the bug.
  What survives from the investigation, because it is good practice independent of the cause:
  `VideoGrid.pane_detached` still writes the session before a pane is torn down, `closeEvent` still
  writes the autosave and geometry before `video_grid.shutdown`, and `tests/conftest.py` still
  neutralises the startup diagnostics probe so background work cannot land on an unrelated test.
  A manual `windows-diagnostic.yml` workflow existed and was deleted; do not restore it.

### Cross-platform pressure audit (D-040)
- Rendering is no longer platform-specific at all (D-075): every OS decodes to a `QImage` and
  blits it, headless or not, so CI exercises the same path a desktop does. Timeline, seek, decoder,
  shutdown, and packaging contracts are exercised by the 3-OS × 2-Python workflow. Release
  installers still require their native smoke tests, because packaging and window creation remain
  platform work even though rendering does not.
- Burst video opens are serialized through pane readiness, not merely through probe completion.
  A seek arriving before the decoder has opened its file is retained and replayed once it has
  (`VideoPane._pending_seek`), and the next pane is not constructed before the current one is ready
  — now to keep panes in the order the user picked them rather than because a decoder demands it. The native Windows demo probe verifies four ready videos, 12 data channels,
  empty queues, and a responsive event loop.
- Every CI PyInstaller bundle must pass bounded headless startup before upload. Each staged-media
  release bundle additionally generates the demo in a fresh isolated directory and must load four
  ready video panes plus all 12 data channels before the smoke process exits successfully.
- Pyramid sidecar writes use a bounded three-worker pool. The unchanged 180 M-sample engineering
  benchmark dropped from 3.25 s to 2.07 s on the audited Windows machine; write failures propagate
  instead of reporting a successful import, and all-NaN blocks no longer emit misleading warnings.
- Hardware-decode probe errors are retained in diagnostics — the probe now only reports what
  FFmpeg was built against and constructs nothing — and disk probes use unique temporary files so
  concurrent app instances cannot collide.
- Production-code guards reject `QApplication.processEvents()`, `shell=True`, and
  `except Exception: pass`. Expected transient media failures are logged rather than silently
  becoming a blank pane.

### Fixed (this PR — Phase 4 stabilization)
- Left-pane vertical QSplitter: `_left_splitter` in `main_window.py`; state persisted in QSettings `splitter/left`
- Video/3D horizontal QSplitter: `_media_splitter` gives the video grid and `Tracking3DPane` a
  draggable vertical handle; state is persisted in QSettings `splitter/media`. Complete cached
  `name_x` / `name_y` / `name_z` triplets render as the current pose with orbit, wheel zoom, and
  Fit View controls (D-041). Bones come from the session when it declares them and are
  otherwise the AOL rig's `DEFAULT_SKELETON_CHAIN` (toe-to-toe through `head_bar`, skipping parts
  the export lacks), and failing that are detected from pairwise rigidity by `core/skeleton.py`,
  drawn dashed and rooted on the vertical axis; **Display → Skeleton** pins
  Auto / Detected / Off (D-082). **Thickness** draws only session-declared bones as shaded
  cylinders, with an absolute diameter in the calibration's coordinate units (normally mm); detected
  bones remain dashed. All 3D tools sit below the scene in the video tools' glyph style;
  **Display → 3D body-part names** toggles names independently of videos, undoably and
  per session (D-237). Names never imply topology.
- Reset Plots: `PlotPane.reset_action`, shown in View (Ctrl+0) and as the plots' own button (D-167), and shortcuts dialog; the Data Streams twin was removed (D-126)
- Transport UX: the full-width **Data Streams** section is distinct from both plots and the
  seek/transport section with the same splitter handles used for video/plot resizing (drawn end to end, D-106). Its header owns Hide, and its font-scaled lanes show up to ten rows in Compact density before scrolling. Preferences sets the density and visible-row caps (D-171). Status is in the status bar; loop and speed sit beside playback (D-170); video tools are under the videos (`ui/view_toolbar.py`).
  Playhead controls precede master time and the seek bar; end time follows it.
  Evidence renders source coverage, annotations, data
  gaps, accepted TTL matches, and playhead; the native handle resizes it against the video/plot workspace,
  never the seek/controls area. A fixed source-label
  gutter prevents coverage from painting beneath labels. It uses the
  system accent for video/TTL evidence. A session may name a shared lane for items
  that cover one span — AOL puts pose and ROI-metric exports in one `Video tracking`
  lane rather than one per file, keeping the cameras' own lanes (D-083).
- VFR: integrity is derived from presentation timestamps; its on-video OSD reports the current
  timestamp-derived rate, range, and nominal declaration, never a misleading single average rate.
- Bug: `video_grid._panes` → `video_grid.panes` (AttributeError on annotate)
- Bug: compact video summaries now receive the codec already probed by the video loader (no false `UNKNOWN`)
- Video availability: panes outside their mapped source bounds pause and show `No Footage`, matching Data Streams coverage
- Bug: negative relative master time is displayed as signed elapsed time (for example `-00:00:01.234`), never a wrapped clock value
- Bug: `Any` not imported from `typing` in `main_window.py`
- Bug: `_start_csv_import` → `_start_data_import` (AttributeError on session restore with sensors)
- Bug: `_update_window_title()` called but never defined — removed phantom call in `_on_channel_remove_requested`
- Bug: source-property copy text preserves the serialized path spelling instead of normalizing a
  foreign-platform path with the runner's `pathlib` implementation.
- Drag/drop routes files and directories through `LoaderRegistry` capability negotiation. Video
  workers are retained until their QThread finishes, so dropped videos now open reliably; Neo,
  tracking, sensor, and third-party source types route to their matching import pipeline.

### mypy is clean — keep it that way (V-07)
Both `mypy src/avialsync/core` (strict) and `mypy src/avialsync` report **0 errors**, with no
`ignore_errors` override anywhere. The only suppression in `pyproject.toml` is
`ignore_missing_imports` for third-party packages that ship no stubs (av, pyqtgraph, neo,
quantities, pyarrow) — that silences the *absence of stubs*, not errors in our own code.

Do not add an `ignore_errors` block to make a change land. Removing the previous 11 uncovered two
real crashes: `_CameraRow.update()` shadowed `QWidget.update()` (so the widget could not be
repainted) and `SidebarPane` assigned a `QScrollArea` over `QWidget.scroll`. The handful of
`# type: ignore` comments in the tree each name a specific stub or typing limitation and say why —
`engine/snapshot.py`'s documents a PySide6 stub that contradicts the runtime. A bare `# type:
ignore`, or one added to land a change, is a rejected PR (AGENTS.md, coding standards).

---

## Module Map

| File | Responsibility | Key API |
|---|---|---|
| `core/timeline.py` | Single master clock — HEADLESS, no PySide6. Exact mappings interpolate by binary search: `np.interp` copies read-only arrays (D-201) | `MasterClock`, `TimeMap`, `ClockState`, `PreparedExactMapping` |
| `core/session_time.py` | The session's declared zero, after NWB's `session_start_time`. A source carrying wall-clock time is **placed** against it through its own TimeMap — nothing is rewritten | `is_absolute()`, `reference_epoch()`, `rebase_offset()`, `ABSOLUTE_EPOCH_FLOOR` |
| `core/pyramid.py` | Decimation pyramid (1×/16×/256×/4096×). A reader's level cache is locked, so a plot row's reader can also serve the page worker and `reopen` never caches a replaced generation | `PyramidReader`, `PyramidBuilder` |
| `core/cache.py` | Binary cache in one per-user folder, content-hash key; entry naming and its `source.json` ownership record (D-160) | `CacheManager`, `cache_root()`, `cache_dir_for()` |
| `core/cache_leases.py` | Process-local reader pins shared by cache replacement, pruning, and removal (D-200) | `GenerationPin`, `pin_reader_directory()`, `cache_entry_pinned()` |
| `core/cache_store.py` | The only code that deletes from the cache: lists entries, finds a trial's, and trims old or over-budget entries only inside `sources/` with our record (D-160, D-199) | `list_entries()`, `entries_under()`, `remove_entries()`, `remove_all()`, `trim_cache()`, `working_folders()` |
| `core/sidecar_names.py` | How a sidecar beside a source is named: full name, dots → `_`, plus a tag (D-160) | `beside()`, `flat_name()` |
| `core/artifacts.py` | Registry of authored file and export kinds (D-197); cache excluded | `SESSION_SCHEMA_VERSION`, `KINDS`, `ArtifactKind`, `get_kind()` |
| `core/artifact_io.py` | Validate, stage, sync and atomically publish files or directories; waits out a momentary Windows refusal (scanner, or a reader racing a replace). Read authored sidecars through `read_text()`, never `Path.read_text`, or a racing read drops the user's work on adopt | `publish()`, `publish_dir()`, `read_text()` |
| `core/artifact_provenance.py` | Versioned provenance and JSON companions for strict external layouts | `record()`, `write_companion()` |
| `core/annotation_io.py` | Headless CSV writer for timeline point and range markers | `write_marker_rows()` |
| `core/source.py` | Plugin ABCs — time-series/video APIs plus `ImagingSource` for random-access 2D frames; `VideoSource.prepare_is_atomic()` marks an uncancellable conversion; `TriggerSource` returns evidence instants | `TimeSeriesSource`, `VideoSource`, `ImagingSource`, `ImagingMetadata`, `TriggerSource` |
| `ui/coverage_lanes.py` | Where each source has data, where its alignment is **measured** rather than extended past the last sync point, and where it stops and resumes. Always the whole session — never auto-ranged to the overlap | `CoverageLanes`, `SourceCoverage`, `SourceCoverage.extrapolated()` |
| `ui/sync_acceptance.py` | Gathers what the wizard may offer -- references on their own clocks with their accepted mappings, targets acceptance can place -- and places a video, sensor, or trigger file by one path for accept, undo, and redo (D-201) | `collect_sync_evidence()`, `install_sync_mapping()`, `accept_sync_proposal()` |
| `ui/trigger_dialog.py` | Where the user says what each trigger column **is**. Leads with the kind, because the difference between a strobe and a trigger is the difference between an exact mapping and a fitted one | `TriggerEvidenceDialog`, `TrainChoice` |
| `engine/trigger_worker.py` | Reads every declared train in one job, off the UI thread. All or nothing — a partial set leaves the user to notice which train went missing | `TriggerReadWorker`, `TriggerTrainResult` |
| `loaders/trigger_csv.py` | Trigger evidence from a delimited file, either a sampled line or a column of event times. The config declares each train's `TriggerKind` — `suggest_trains` never guesses `frame_strobe` | `TriggerCSVSource`, `LEVEL`, `TIMESTAMPS` |
| `core/session.py`, `core/session_io.py` | `.avv` session JSON and content-addressed exact-sync sidecar I/O (`exact-sync-<digest>.npz` reused when unchanged, stale sidecars pruned on publish), schema v15: `plot_view_mode`, `pinned_channels`, `reprojection_markers`, and `prop_tracking` (D-252, D-255, D-256); v14 adds per-channel visibility overrides (D-202); v13 adds imaging stacks with their import choices, time map and display view (D-190); v12 holds drift as ms/h (D-184); earlier versions retain their defaults | `SessionState`, `VideoEntry`, `ImagingEntry`, `SensorEntry`, `MarkerEntry`, `SyncProvenance`, `exact_mapping_dir()`, `exact_pair_filename()` |
| `loaders/imaging_loader.py` | Lazy HDF5 hyperslab and TIFF page readers (plain, OME, ScanImage-interleaved); per-channel reads; a missing dataset/axes/depth/frame rate raises `ImagingChoiceRequired` rather than being guessed | `HDF5ImagingLoader`, `TIFFImagingLoader` |
| `core/imaging_axes.py` | Default reading of a stack's dimensions (valid tag, else sizes) and every valid alternative, named by meaning and size for the pane's Axes list | `default_axes()`, `axis_choices()`, `describe_axes()` |
| `core/imaging_display.py` | Headless display maths: per-channel reference window + brightness/contrast, centred odd-length moving average, additive colour overlay | `ImagingView`, `ChannelView`, `compose()`, `average_range()`, `auto_window()` |
| `engine/imaging_probe.py` | Registered background metadata probe; emits `finished`, `needs_choice` or `error` | `ImagingProbeWorker` |
| `engine/imaging_reader.py` | The pane's reader thread: coalesced requests, byte-bounded raw-plane cache, render off the UI thread | `ImagingReadWorker` |
| `ui/imaging_pane.py` | Imaging viewer below the 3D view, following the master clock; owns the reader thread; picture and display controls only — offset, drift, properties and removal are the card's (D-196) | `ImagingPane` |
| `ui/imaging_card.py` | An imaging stack's Sources card: picture summary, Timing disclosure, overflow (Properties, Copy details, Remove) | `ImagingInfoWidget`, `describe_picture()` |
| `ui/imaging_controls.py` | Headed Channel / Colour / Brightness / Contrast grid: a named tick box per acquired channel (always shown), its display colour apart; Average (Off, ±1 … ±15 frames) and Auto levels below | `ImagingControls` |
| `loaders/nwb_roi_grid.py` | Every ROI of an NWB plane segmentation as one tile of a grid image per frame: raw crops when an image series on that plane covers the masks, else the ROI's ΔF/F (or fluorescence) on its mask; offered by the NWB session beside the series | `NWBRoiGridSource`, `find_roi_grids` |
| `loaders/roi_grid_layout.py` | Shared ROI mask crop geometry and guttered tile packing for NWB and AOL cell grids | `geometry()`, `pack()`, `mask_crop()` |
| `loaders/aol_microscope_trial.py` | Read-only MATLAB v7.3 microscope trial metadata (timing fields read directly or through MATLAB cells), line timing, display-oriented tile layout, the lab's green-channel record; `verify=False` reads names only for scans | `MicroscopeTrial`, `read_trial()`, `is_microscope_trial()`, `tile_origins()`, `declared_green_channel()` |
| `loaders/aol_ribbon_scan.py` | "Imaging Stack (MATLAB)": a trial as one gutterless mosaic, `trial_folders` for an experiment, each trial at its stored `trial_starts` (three trials cached), or one `RibbonScan_ROI_*.mat` raw (`uint16`, its own line-clock times, `Log.txt` rate before asking); planes as MATLAB shows them (D-203, D-204) | `AOLRibbonScanSource` |
| `loaders/aol_mosaic_layout.py` | Where each ribbon tile sits: the controller-style branch tree from `thin_mask.mat` (branches as columns, segments stacked, population patches packed), the lab's analysis map, or a square grid (D-204) | `choose_layout()`, `branch_layout()`, `analysis_layout()`, `MosaicLayout` |
| `loaders/aol_camera_join.py` | "Video (Joined Trials)": a camera's per-trial recordings read in place from a manifest (each file at its trial's start, gaps kept) with a timestamp sidecar, each segment at its pairing's offset and trimmed to its trial; where camera recordings are looked for (trial folders, beside them, the camera data folder, a sibling `<date>/<experiment>` mirror) (D-205, D-208) | `AOLJoinedCameraSource`, `find_recordings()`, `recording()`, `camera_segments()`, `configure_camera_roots()` |
| `ui/video_levels.py` | Each camera's display levels: the one authority the pane popover, the inspector panel, undo (`SetVideoLevelsCommand`) and the session go through; applies to the decoder and the pane's pressed levels button (D-209) | `request()`, `request_auto()`, `measured()`, `apply()`, `restore()`, `saved()` |
| `ui/tracking_timing.py` | A pose source's timing and reader teardown after load: overlay calibration to its camera's frames, live Offset/Drift for its overlay and 3D readers, the source card's lock while a camera times it, and releasing readers/pins before removal or provisional-rate rebinding (D-214) | `calibrate_overlay_timing()`, `apply_mapping()`, `timing_owner()`, `show_timing_owner()`, `release_pose_source()`, `teardown_for_rebind()` |
| `engine/stimulus_grid_export.py` | Stimulus grid movie: picture rows (cameras, imaging) by event columns, sensor bands beneath; output schedule merges every row's frame changes (D-210) | `export_stimulus_grid()`, `GridVideo`, `GridImaging`, `GridBand`, `plan_grid()` |
| `engine/stimulus_grid_bands.py` | One band per sensor group: streams in colour, events faint, mean bold, overlay ≤4 else stacked lanes on one amplitude, trigger line and cursor (D-210) | `GridBand`, `GridStream`, `event_mean()`, `stack_height()` |
| `engine/stimulus_grid_imaging.py` | An imaging row rendered by the viewer's reader with its view and zoom crop, frames held by `frame_index_at` (D-210) | `GridImaging`, `ImagingRow` |
| `ui/stimulus_grid_rows.py`, `ui/stimulus_grid_sources.py` | The dialog's Rows list (tick, reorder, per-group overlay/stacked, size estimate) and the session snapshot it is built from, including queued plot rows, session event sources, and per-event clip specs (D-210) | `GridRowsPanel`, `camera_rows()`, `imaging_rows()`, `sensor_groups()`, `event_sources()`, `event_clips()`, `has_stimulus_inputs()`, `build_stimulus_dialog()` |
| `loaders/aol_camera_recordings.py` | Camera recordings dropped without trials: finds their microscope experiment (sibling `<date>/<experiment>` or the saved-data setting), or joins each camera's recordings on the camera clock (D-208, D-217) | `trials_for()`, `by_clock()`, `is_plain()` |
| `loaders/aol_trial_encoder.py` | "Rotary Encoder (MATLAB)": the wheel speed (rpm) the controller logs in each trial's `params.mat`, each trial at its stored start and bounded by its stored length (D-217); only `encoder_velocity`, and not added when an open camera session has `encoder_log.txt` (D-208) | `AOLTrialEncoderSource`, `read_wheel_speed()`, `has_wheel_speed()` |
| `loaders/aol_trial_stimulus.py` | The stimulus TTL a trial commanded, rebuilt from the controller object's saved settings (`#refs#` group with Delay/PulseWidth/N_Stims/Period/EnableInFuncProtocol); exact edges, 1 kHz between, flat when off. `AOLTrialEncoderSource` serves it as `stimulus_ttl` beside `encoder_velocity` (D-211) | `read_stimulus()`, `StimulusSchedule`, `ttl_trace()` |
| `loaders/aol_trial_matching.py` | Camera recordings paired with microscope trials by clock: zone from trial folder names, camera-PC skew by consensus, one-to-one in time order, then a lone leftover by order; off-trigger recordings keep their clock offset (D-208). Also the single-camera trial search (D-202) | `match_cameras()`, `CameraRecording`, `CameraPairing`, `first_frame_stamp()`, `match_trial()` |
| `loaders/aol_microscope_session.py` | One-trial or experiment-folder microscope session scan; drops derived outputs outside `roi_activity` | `AOLMicroscopeTrialSource`, `is_microscope_trial()` |
| `loaders/aol_camera_recordings.py` | Camera recordings dropped without trials: finds their microscope experiment (sibling `<date>/<experiment>` or the saved-data setting), or joins each camera's recordings on the camera clock (D-208, D-217) | `trials_for()`, `by_clock()`, `is_plain()` |
| `loaders/aol_trial_matching.py` | Trial day selection, shared-zone inference, and unique containment/nearest-start matching | `derive_utc_offset()`, `match_trial()` |
| `ui/imaging_frame_view.py` | The imaging picture with its own zoom and pan, or a message in its place; replaces the QLabel that could not shrink below its last pixmap | `ImagingFrameView` |
| `ui/zoom_controls.py` | Zoom in / zoom out / reset glyph strip shared by the video, imaging and 3D panes; each owner keeps its own zoom | `ZoomControls`, `ZOOM_STEP` |
| `ui/imaging_integration.py` | Import, choice prompts, mapping, coverage, undo and session placement for imaging sources | `load_imaging()`, `restore_entries()`, `record_view()` |
| `core/inspection.py` | Headless dataclasses for import stats + integrity (D-020); carries recorded messages into the sidecar manifest (D-078) | `ImportReport`, `IntegrityFlags`, `SourceInspection` |
| `core/messages.py` | Headless record for free text the rig stored with the data (D-078) | `Message`, `clean()`, `bounded()`, `MAX_MESSAGES` |
| `core/triggers.py` | What a TTL train is evidence **of**, which depends on which way the wire ran. Keeps both edges, so a strobe is timestamped at its exposure midpoint and carries its duration | `TriggerKind`, `TriggerTrain`, `extract_pulses()`, `locate_drops()`, `reconcile_with_frames()` |
| `core/alignment.py` | The model ladder: exact → piecewise → affine → shift → unvalidated, chosen from the evidence and the span rather than offered as a dropdown | `choose_method()`, `fit_piecewise()`, `drift_is_identifiable()`, `residual_trend()`, `demote_to_shift()` |
| `core/sync.py` | Headless synchronization evidence/model layer (D-026, D-201). Carries match rate, ambiguity margin, plausible-rate search, physical exact-evidence contract, precision quality, and bounded display summary | `SyncEvent`, `SyncProposal`, `AlignmentMethod`, `SyncFit.describe()`, `prepare_display_summary()`, `SyncProposal.applicable`/`.refusal` |
| `core/channel_reader.py` | Master-clock view of a cached channel + scoped identity (D-045). `sample_at()` retains cursor clamping; `available_sample_at()` rejects times outside coverage or inside timestamp gaps for prop motion evidence | `MappedChannelReader`, `ChannelKey`, `disambiguate()` |
| `core/point_edits.py` | Hand corrections to tracked points, in memory — sparse overrides keyed by `(source, body part, sample index)`. HEADLESS. **Never writes the pose file or its cache** (D-099) | `PointEditStore`, `PointKey`, `PointMove` |
| `core/point_edit_sidecar.py` | Where those corrections live: `<pose name>_<ext>_avialfix.csv` beside the source, written on every edit. Commented header, atomic replace, emptied never deleted (D-099) | `sidecar_path()`, `is_correction_path()`, `read()`, `write()` |
| `core/calibration.py` | Multi-camera calibration in anipose's `calibration.toml` form (OpenCV model, no OpenCV). Linear triangulation, and fitting a camera from 3D↔2D pairs when the file is lost — a fitted camera **projects** correctly but its intrinsics are not physical (D-112) | `CameraModel`, `Calibration`, `read_calibration()`, `write_calibration()`, `triangulate()`, `fit_camera()` |
| `core/calibration_ref.py` | Which calibration a session uses: `pose-3d/calibration_ref.txt` (video names + one `.toml` path), copied between experiments from the same rig; falls back to `calibration.toml` in `pose-3d/` or the session folder. A Windows path (`C:/…`, `\\server\…`) is kept as written, never joined onto this folder. **Never overwritten**: `keep_aside()` renames an existing one to a dated name first (D-112, D-114) | `locate()`, `read_ref()`, `write_ref()`, `keep_aside()`, `unused_name()`, `camera_names()`, `pose3d_dir_for()` |
| `core/custom_markers.py` | Hand-placed 3D markers: store keyed `(name, frame)`, plus their files — `<Cam>_eks_custom_markers.csv` (DLC layout, the clicks, **the authority**) beside each 2D pose file and `_eks_custom_markers.csv` (anipose layout, derived) beside the 3D one. HEADLESS (D-112) | `CustomMarker`, `CustomMarkerStore`, `write_2d()`, `read_2d()`, `write_3d()`, `read_3d()`, `is_custom_marker_path()` |
| `ui/controllers/custom_marker_controller.py` | Add 3D Marker end to end: name → calibration (`calibration_controller`) → one click per camera → triangulate → `SetCustomMarkerCommand`. Also drag re-triangulation, delete, persistence and adoption. A camera with no 2D pose file keeps its markers in `pose-3d/`, never beside the video (D-112, D-114) | `toggled()`, `on_clicked()`, `on_moved()`, `delete()`, `persist()`, `adopt()`, `points_at()` |
| `core/wheel.py`, `core/rotary_motion.py`, `core/rotary_calibration.py` | A running wheel as a model: what was declared (`WheelSpec`: bar count, units, radius), clicked (`EndClick`), fitted (`WheelGeometry`, `WheelFit`), and what turns it (`EncoderBinding`, `WheelCheck`). `PeriodicRotaryMotion` corrects an unwrapped degree encoder reading with positive gain and repeatable periodic harmonics; `EncoderBinding` applies its independently video-verified direction to the whole transfer. `fit_periodic_rotary()` turns generic cyclic observations into an explicitly unaccepted `RotaryCalibrationProposal`, with residuals; it knows no rig, camera or file schema. `bar_ends(turn)` generates every bar; `project_bars()` into a camera; `Wheel.bar_diameter` is the display-only value set by eye, in the measured radius's units, converted to calibration units by `Wheel.world_per_unit` (fitted ÷ measured radius), drawn as cylinders in the 3D view only (D-128, D-129, D-130, D-221, D-222). `fit_issue()` is the one quality rule; it words a "Poor fit" warning and never hides a wheel (D-121, D-123). HEADLESS (D-113) | `Wheel`, `EncoderBinding.turn()`, `PeriodicRotaryMotion`, `RotaryHarmonic`, `RotaryObservation`, `RotaryCalibrationProposal`, `fit_periodic_rotary()`, `WheelGeometry.bar_ends()`, `project_bars()`, `fit_issue()`, `facing()`, `camera_centre()` |
| `core/belt_rollers.py`, `core/physical_props.py`, `core/ladder_support.py`, `core/plane_view.py`, `core/visual_prop_tracking.py`, `core/prop_motion_calibration.py` | Headless prop foundation (D-149, D-154, D-157, D-162–D-165, D-227): ladder clicks resolve independently; a ladder declares side-rail or centre-beam support (`support_bars()`) and an optional `RungPattern` extrapolated per view (`lay_out_rungs()`, homography in `PlaneView`); a step may carry an irregularity tag; a belt is placed from four clicked top corners (`rollers_from_corners()`) or one camera's `BeltSideView`, sized by measurements; measured two-roller belts have analytic loop motion and tessellated surfaces, while legacy point paths remain; ball quaternion channels and visual frames retain evidence. Saved channel checks fit non-mutating belt phase/physical-scale and ball sensor-axis proposals with pixel residuals. `belt_visual_problem()` and `ball_visual_problem()` distinguish geometry mismatch and ambiguous evidence. Fixed support never follows material motion. `PropStore` holds all four kinds; `WheelView` filters it. Observers never write files | `BeltRollers`, `BeltSideView`, `rollers_from_corners()`, `side_rollers()`, `PlaneView`, `BeltProp`, `support_bars()`, `lay_out_rungs()`, `RungPattern`, `LadderLayout`, `StepIrregularity`, `BallProp`, `BeltMotionCalibrationProposal`, `BallMotionCalibrationProposal`, `fit_belt_motion()`, `fit_ball_motion()`, `BeltVisualFrame`, `BallVisualFrame`, `belt_visual_state()`, `belt_visual_problem()`, `belt_visual_travel()`, `ball_visual_state()`, `ball_visual_problem()`, `PropStore`, `WheelView` |
| `core/prop_context.py`, `core/prop_write_queue.py`, `ui/prop_context.py` | Immutable portable projection snapshots and explicit source references; one worker-drained latest-revision queue; saved reference-camera and projection resolution without calibration-file IO (D-245) | `PropCamera`, `PropContext`, `PROP_VERSION`, `PropWriteQueue`, `capture()`, `models()`, `frame_and_time()`, `frame_master_time()` |
| `core/prop_file.py`, `core/wheel_file.py` | Canonical versioned `pose-3d/<name>_prop.toml` records for all four kinds, preserving wheel fit/click/binding evidence, optional versioned periodic encoder transfer, and kind-specific geometry. No legacy wheel-sidecar reader; damaged/future records report per-file issues without hiding good props | `write_prop()`, `write_ladder()`, `write_belt()`, `write_ball()`, `write_wheel()`, `read_props()`, `read_wheels()`, `prop_path()`, `PropFileIssue` |
| `ui/props_app.py`, `ui/props_panel.py`, `ui/prop_motion.py`, `ui/wheel_tab.py`, `engine/prop_motion_calibration_worker.py` | One Props inspector switches among ladder clicks, wheel placement/review, and belt/ball geometry, channel binding, visual tracking, checks, and explicit video-fit review/apply. Belt/ball geometry edits retain visual clicks and immediately report whether the declaration matches them (D-162). The registered camera/3D overlay draws fixed support and observed moving marks separately; `prop_motion` reads gap-aware mapped channels at presentation time or solves exact visual frames. The calibration worker produces a proposal off the UI thread; applying it is one document command. Sidecar IO uses registered jobs | `PropsApp`, `PropsPanel`, `PropsTab`, `WheelTab`, `PropMotionCalibrationWorker`, `frame_time()`, `material_point()`, `visual_state()`, `check_click()`, `fit_motion()`, `apply_motion()` |
| `ui/prop_support_drawing.py`, `ui/belt_placement.py`, `ui/belt_placement_controls.py` | Dashed extrapolated rungs and support bars per camera and in 3D; belt placement clicks (solid where clicked, dashed where projected); turning four placement clicks plus typed measurements into belt fields (D-164, D-165) | `rung_pixels()`, `rung_positions()`, `placement_pixels()`, `side_view_pixels()`, `place()`, `kept()`, `BeltPlacementControls` |
| `ui/label_layout.py` | Places every overlay label after the geometry: pill backing, inside the picture, clear of labels, marks and pane chrome, fewest crossed lines, leader line when pushed out (D-166) | `LabelLayout` |
| `ui/prop_overlay.py`, `engine/prop_file_worker.py` | Registered physical-prop drawing distinguishes observed squares from dashed projections and leaves unknown points unjoined. Workers keep sidecar IO off the UI thread | `draw_props()`, `PropFileReadWorker`, `PropFileWriteWorker` |
| `ui/prop_record_controls.py` | Shared live Save / Remove actions, button presentation, accessibility, and availability explanations for all four prop kinds; whole-record saving/removal routes through `PropsApp.save_prop()` / `remove_prop()` | `PropRecordActions` |
| `ui/ladder_pattern_controls.py` | Current first/last and neighbouring-rung modes, shared anchor selection/readiness, preserved pending count, and explicitly named pending-step acceptance | `LadderPatternControls`, `seed_steps()`, `seed_positions()` |
| `core/wheel_fit.py` | Fits a wheel to both ends of 2–3 clicked neighbouring bars. **The bar count is an input**, and **the clicked bars are neighbours in click order**: slots are never re-derived from angles, so a wrong radius cannot scatter them (D-123). Two bars fit two mirrored wheels; a mirror starting 50× worse is refined only for Flip. `fit_labelled()` tries all bars with the typed radius, bars 1–2, then the clicks' own radius; a typed radius more than 2× off the clicks gives way even if reprojection looks plausible (D-161). Otherwise it keeps the first plausible fit, or the first that exists | `fit_wheel()`, `fit_labelled()`, `LabelledFit` |
| `core/wheel_check.py` | Tests the encoder against the video: a click on any bar end fixes the turn modulo one bar gap; two informative checks settle the direction. The same durable checks become generic cyclic observations for rotary fitting (D-113, D-222) | `observed_turn()`, `motion_observations()`, `check()`, `settle_sign()`, `CheckResult` |
| `core/wheel_file.py` | Wheel-specific tables inside the canonical `_prop.toml` record: clicks (the authority) + fit + binding + checks; a removed wheel keeps its prop record marked `removed = true` (D-155) | `write_wheel()`, `write_removed()`, `read_wheels()` |
| `core/toml_format.py` | The TOML writer shared by `calibration.toml`, wheel, and prop files, laid out as anipose writes; quoted strings also escape pasted control characters so a prop label can reopen | `toml_value()`, `write_atomic()` |
| `ui/controllers/rig_paths.py` | Where a recording's pieces are, for the marker, calibration and wheel controllers alike: camera names, open videos, the shared recording's `pose-3d` folder (also for generic cameras in subfolders), each camera's 2D pose file, and **the one frame-on-screen authority** (D-114, D-132). Helpers take `RigPathsContext`, not a window (D-148) | `RigPathsContext`, `camera_name()`, `open_videos()`, `pose3d_dir()`, `pose_2d_file()`, `frame_at()` |
| `ui/controllers/calibration_controller.py` | The rig's calibration: resolve, import, fit (background job), and reprojection. The Import/Compute question is asked **only** for a gesture that asked for it; an overlay switch or Show All posts a notification with "Choose Calibration…" instead (rule 11). `CalibrationError` goes through `report_failure` (rule 12) (D-114). `calibration_quietly` is retried as each camera pane is added and extends a calibration taken with fewer cameras open, so wheels and markers read back from disk draw on every camera of a reopened session (D-125) | `CalibrationState`, `acquire_calibration()`, `resolve_calibration()`, `calibration_quietly()`, `reprojected()`, `reprojection_toggled()`, `REPROJECTION_OVERLAY` |
| `ui/marker_overlay.py` | What a camera's overlay draws besides the tracking: hand-placed markers (rings, grabbable in Fix Tracker), reprojection (crosses), the wheel (lines). `ResolvedPoint` lives here (D-114) | `MarkerOverlayMixin`, `ResolvedPoint` |
| `ui/video_grid_overlays.py` | Routes tracking, corrections, markers, reprojection and the wheel to panes, holding each for a pane built later (D-114) | `GridOverlayMixin` |
| `ui/controllers/wheel_controller.py`, `ui/controllers/wheel_rotation.py`, `engine/rotary_calibration_worker.py` | Wheel placement starts from Props: select any point 1A–3B or Next Point. Each click re-projects at once and **generates the wheel as a registered background job** (`WheelFitWorker`, one at a time, a click during it fitted when it returns); the Wheel page says "Generating wheel…" and Done Labelling waits for the latest clicks' fit (rule 3, D-123). Done Labelling is live from the moment both ends of bars 1 and 2 have two real camera clicks each and stays live through bar 3 (D-122). **The wheel is always drawn, however poor**; a poor fit is a warning with Re-place, never hidden (D-123). `wheel_rotation` collects later-frame clicks, fits a generic periodic proposal in `RotaryCalibrationWorker`, and explicitly applies it as one undoable binding command (D-222). A plugin-supplied generic model follows the same review path. The notification strip says when it is first generated. Done Labelling is one `SetWheelCommand`. Action availability refreshes when a queued video pane is created | `toggled()`, `on_clicked()`, `select_end()`, `next_end()`, `accept()`, `start_checking()`, `start_motion_calibration()`, `wheel_rotation.start()`, `wheel_rotation.fit()`, `wheel_rotation.apply()`, `stop_checking()`, `replace()`, `reset()` |
| `engine/prop_file_worker.py` | The one registered background reader and writer for all four prop kinds, including video-only wheel reopen (D-132, D-155) | `PropFileReadWorker`, `PropFileWriteWorker` |
| `ui/controllers/wheel_display.py` | What a wheel draws per frame: bars cached by frame index, encoder at the frame's presentation time, read through the plot row's own `MappedChannelReader.available_sample_at` -- the value the Values tab shows -- never a second reader (D-131, D-199); no file IO and no projection on the paint path (D-113, D-116). A projected mark's click target is eight *displayed* pixels at the pane's zoom (D-120) | `pane_drawing()`, `scene()`, `refresh()`, `sample()`, `encoder_binding()`, `frame_and_time()`, `projected_hit_radius()` |
| `ui/controllers/wheel_placement.py` | The wheel being labelled, read without a window: its real clicks, the missing-view projections two clicks give (display only, never fit or file evidence, D-116), when Done Labelling is live (bars 1 and 2, not while a fit is running, D-122, D-123), and the Wheel page's review text, including what `fit_labelled` had to give way (a third bar, or a typed radius — with a units hint when it is ~10×/100×/1000× off) | `WheelPlacement`, `estimate_missing()`, `placement_view()`, `describe_adjustment()`, `end_label()` |
| `ui/controllers/wheel_generation.py` | Generating the wheel being labelled as a registered background job, one at a time, re-running for clicks made meanwhile; announces the first generated wheel and a poor fit once each (D-123) | `refit()` |
| `ui/controllers/wheel_edits.py` | Changing a placed wheel from the Wheel page in Props: bar count, units, radius (re-fit from its own clicks in the background; the latest edit wins), encoder direction and ratio, bar diameter (`preview_bar_diameter` draws a drag without recording; `edit_bar_diameter` commits, and `SetWheelCommand.merge_with` joins a run of diameter-only steps), removal. Each is one `SetWheelCommand` (D-113, D-128) | `edit_spec()`, `edit_bar_diameter()`, `preview_bar_diameter()`, `edit_binding()`, `remove()`, `spec_from()` |
| `ui/wheel_overlay.py` | Painting a wheel over video: thin neutral lines, dashed until accepted, bar 0 ticked; clicked ends are labelled rings and missing-view estimates labelled dashed diamonds. Placement cues elide to the pane width (D-113, D-116, D-120) | `WheelBar`, `WheelDrawing`, `draw_wheel()`, `draw_wheel_clicks()` |
| `ui/wheel_panel.py` | The Wheel page's editor and non-modal review: selected point 1A–3B, click count, Next Point, estimate explanation, fit and Done Labelling. A poor fit leads with "Poor fit" and what to check, then the full report, including the radius the clicks imply (D-123). A placed row can Adjust Rotation (slide the drawn bars onto the video, Save Frame), Fit Rotation, inspect its RMS, and explicitly Apply Proposed Fit (D-222, D-223). Each row also has **Encoder offset**: the encoder source's own offset from its Sources row, applied through `wheel_edits.edit_encoder_offset` (D-124), and **Bar diameter** (`ui/bar_diameter_field.py`: drag previews, release or typing commits, D-128) | `WheelPanel`, `PlacementView`, `describe_fit()` |
| `ui/wheel_tab.py` | Embedded Wheel page within Props. Its **Wheel model** and **Wheel bars out of sight** check boxes are `ActionCheckBox`es on View → Overlays' own actions (rules 13, 15, D-124) | `WheelTab`, `install_overlay_actions()` |
| `ui/bar_diameter_field.py` | Slider + number for one wheel's bar diameter, 0 to the gap between bar centres. `previewed` while dragged, `committed` on release or a typed value; never resets a held slider (D-128) | `BarDiameterField`, `show_value()` |
| `ui/cylinder_paint.py` | The 3D view's bars as solid cylinders once a diameter is set: an orthographic band one diameter wide, shaded round, closed by foreshortened end faces, painted back to front (D-129) | `draw_cylinders()` |
| `ui/view_toolbar.py` | The row under the video panes, beside (not under) the 3D view: Flag Frame, Fix Tracker, Add 3D Marker, then Snapshot, Fit All Videos and Fullscreen as glyph `ActionButton`s on their menu actions (D-126, D-174) | `ViewToolbar`, `install_fix_tracker_action()`, `install_add_marker_action()`, `install_fit_videos_action()`, `install_snapshot_action()`, `install_fullscreen_action()` |
| `ui/wheel_dialogs.py` | The wheel setup dialog opened from Props; current recording's `SessionLayout.rotary` takes precedence over reusable bar count, units and radius from declared QSettings. The user chooses once in the dialog whether to remember or update defaults, and can forget them without deleting saved prop records | `ask_wheel_setup()`, `WheelSetup` |
| `engine/calibration_worker.py` | Fits the missing `calibration.toml` off the UI thread from the 3D pose + each camera's 2D pose, joined on frame and body part; writes it (`calibration_fitted[-N].toml` when a file is already there) and `calibration_ref.txt`, keeping any previous ref aside (D-112, D-114) | `CalibrationFitWorker`, `CameraFitInput` |
| `engine/wheel_fit_worker.py` | Runs `core.wheel_fit.fit_labelled` off the UI thread for placing and re-fitting a wheel; frozen inputs only; every failure ends the job with `error` so nothing waits forever (D-123) | `WheelFitWorker` |
| `ui/controllers/corrections_controller.py` | Sidecar first, session as the fallback; adopts a pose file's corrections on import and reports a count that does not match. **Also the sample-index ↔ video-frame conversion** (D-099) | `persist()`, `adopt()`, `frame_for()`, `index_for()`, `corrections_by_frame()`, `labeled_frames()` |
| `core/rig_naming.py` | Which camera a file is named after, for the session loader and the import dialog alike; prefix, longest label first (D-146) | `match_label()` |
| `core/pose.py` | What a tracked point is, stated once: loaders declare a `PoseSchema`, consumers read it, nobody splits `_x` off a channel name (D-140) | `PosePoint`, `PoseSchema`, `canonical_name()`, `split_channel()` |
| `core/pose_header.py` | The DLC/LightningPose CSV header detail: 3 rows, or 4 when multi-animal; builds the schema via `PoseHeader.pose_schema()` (D-136, D-140) | `read_pose_header()`, `parse_pose_header()`, `PoseHeader` |
| `core/pose_export.py` | One streamed edited pose copy: raw-column corrections before identity routing, all per-point fields moved, scorer renamed, corrected likelihood forced to 1.0 (D-100, D-145) | `write_corrected_copy()`, `corrected_copy_path()`, `SCORER_SUFFIX` |
| `core/identity_swaps.py`, `core/identity_groups.py`, `core/identity_sidecar.py` | Accepted lane/part flips, group declarations, and the sidecar beside a pose recording (D-141) | `SwapStore`, `SwapEvent`, `SwapGroup`, `groups_for_schema()` |
| `core/edit_program.py`, `core/edit_cache.py` | One composition of corrections and routes, materialised for affected channels in a fingerprinted edited cache generation (D-142, D-143) | `EditProgram`, `materialise()`, `EditedCache` |
| `core/identity_detect.py`, `ui/identity_panel.py` | Evidence-based candidate detection and the one-group/one-part braid with drag-to-swap (D-144) | `detect()`, `IdentityPanel` |
| `ui/controllers/identity_controller.py`, `engine/identity_worker.py` | Sidecar adoption, registered edited-cache rebuild, and source-reader repointing; Show original switches readers back without changing edits (D-141, D-142, D-145) | `program_for()`, `refresh()`, `apply_reader_view()`, `MaterialiseWorker` |
| `ui/identity_panel.py` (gestures) | Three ways to name a frame, one meaning: drag a lane, review a crossing, or press **Swap at playhead** (Ctrl+Shift+S) while watching. Clicking either plot seeks the main timeline | `event_at()`, `index_at()`, `swap_here_requested` |
| `ui/controllers/identity_view.py`, `ui/identity_braid.py` | One selected group and part's evidence, routing, and command-bus gesture (D-144) | `model_for()`, `detect()`, `swap()`, `BraidModel` |
| `core/dlc_export.py` | Corrected frames as DLC or single-view Lightning Pose labeled data; root-relative images, multi-animal DLC headers, whole pose per frame, blank never `0,0` (D-100, D-198) | `write_labeled_data()`, `LabeledFrame`, `collected_data_path()`, `training_csv_path()` |
| `ui/changes_panel.py` | One time-ordered list of flags, ranges, corrected points, and accepted flips; selecting seeks and Delete reverses a change through the command bus (D-100, D-145) | `ChangesPanel`, `ChangeRow` |
| `ui/export_dialog.py` | One row per artifact that has content; retraining adds profile, scorer, and a new bundle-folder destination (D-100, D-198) | `ExportChangesDialog`, `ExportItem` |
| `ui/action_button.py` | A `QPushButton` (`ActionButton`) or `QCheckBox` (`ActionCheckBox`) bound to a `QAction`. Use it wherever a control duplicates a menu command — `QToolButton.setDefaultAction` is Qt's shortcut and does not look like a push button (D-100). `MainWindow._apply_overlay_state` no longer blocks the overlay actions' signals, so followers hear an undo too (D-124) `set_icon_only(glyph)` shows a glyph and keeps the action's text as accessible name and tooltip (D-174) | `ActionButton.set_action()`, `ActionButton.set_icon_only()`, `ActionCheckBox.set_action()` |
| `ui/controllers/changes_export_controller.py` | The one channel the user's own work leaves by; builds the offer and the jobs (D-100) | `available_exports()`, `export_changes()` |
| `engine/changes_export_worker.py` | Writes every selected artifact off the UI thread and reports one answer; publishes complete retraining bundles only after every frame, image, and coordinate validates (D-198) | `ChangesExportWorker`, `AnnotationJob`, `CorrectedPoseJob`, `RetrainingJob` |
| `engine/artifact_write_worker.py`, `ui/controllers/artifact_write_controller.py` | Registered background writer and latest-revision-per-path queue for authored sidecars (D-197) | `ArtifactWriteWorker`, `ArtifactWriteQueue` |
| `ui/export_panel.py`, `ui/export_destinations.py` | Exports inspector buttons follow live File actions; one remembered folder per export kind (D-197) | `ExportPanel`, `choose_file()`, `remember()` |
| `ui/export_sources.py` | Captures all loaded source paths for export guards without growing `MainWindow` or letting controllers inspect its private maps | `loaded_source_paths()` |
| `engine/export_worker.py` | `ReaderReference.source_id` travels into worker-local readers so export provenance names the actual source and publication cannot replace it | `ReaderReference`, `DataExportWorker` |
| `engine/pyav_reader.py` | Headless exact-frame reader: pts table, seek, index-keyed LRU (D-075). No Qt — safe on a worker thread | `PyAVReader.frame_at_time()`, `.frame_at_index()`, `.index_at_time()`, `.time_at_index()`, `.frame_times`, `to_rgb_array()` |
| `engine/player.py` | precise 60 Hz tick; MasterClock ↔ panes ↔ UI. Owns the clock, so no drift correction (D-075) | `Player.seek()`, `.set_playing()`, `.step_frame()`, `.stop()` |
| `engine/seeker.py` | Parallel seek across all video panes | `SeekGroup` |
| `engine/drop_worker.py` | Off-thread drop classification; AOL session fan-out, pose `role` tagging (D-046) | `DropScanWorker` — signals: `finished(candidates, is_aol)`, `session_found`, `error` |
| `engine/partner_search.py` | Registered worker running a session plugin's `find_partner` | `PartnerSearchWorker` |
| `ui/controllers/pairing_controller.py` | Align → Find Matching Recording: search, evidence review, grouped undoable placement of the partner | `find_partner()`, `accept_pair()` |
| `ui/controllers/plugin_controller.py` | File → Plugins (folder, reload, switches) and handing plugins their settings | `fill_plugin_menu()`, `publish_plugin_settings()` |
| `loaders/aol_pairing.py` | AOL settings and camera-to-trial search through the plugin hooks | `AOL_SETTINGS`, `find_aol_partner()` |
| `core/plugin_check.py` | Headless plugin check behind `avialsync plugin-check` | `check_path()`, `list_plugins()` |
| `engine/session_worker.py` | Off-thread `.avv` save/load | `SessionSaveWorker`, `SessionLoadWorker` |
| `engine/cache_worker.py` | Off-thread cache removal for File → Cache (D-160) | `CacheRemovalWorker` |
| `core/trials.py` | A recording's parts (trials, recordings) placed on one timeline: at their recorded start by default, back to back only when a plugin declares it; overlaps and clockless parts left out and named; the shared gap rule (`GAP_FACTOR`, `FrameGaps`); a stream's holes and spans, the gaps no stream has data in, and the view-only `TimeWarp` that collapses them (D-217, D-218) | `place()`, `Part`, `PartPlan`, `Placement`, `into_slot()`, `FrameGaps`, `holes_between()`, `stream_spans()`, `common_gaps()`, `TimeWarp` |
| `ui/controllers/gap_view.py` | Each source's holes between the session's parts (from its own frames/samples), published to Data Streams; the Collapse Gaps Without Data preference and View action (D-218) | `install()`, `refresh_holes()`, `has_data_between()`, `set_collapse()` |
| `loaders/joined_parts.py` | A stream recorded in parts as one source: `JoinedVideoSource` (part files read in place from a manifest with each file's own keyframe table, any codec) and `JoinedTimeSeriesSource` (each part read by its own loader and config, channels unioned, NaN where a part lacks one) (D-219) | `JoinedVideoSource`, `JoinedTimeSeriesSource`, `loader_name()`, `part_stamp()` |
| `core/columns.py` | Columns computed rather than stored: verified regular times (`RegularTimes`, `fit_regular` — exact match only), scaled/int16 values (`ScaledColumn`), zero-memory gap masks (D-216) | `RegularTimes`, `ScaledColumn`, `fit_regular()`, `no_gaps()` |
| `core/channel_store.py` | A cache entry's per-channel layout: collision-free percent-encoded stems (`safe_channel_stem()`), shared dataset `np.memmap` views, small-array RAM loads, grids, optional gaps, values in place (`_layout.json`), time-only bounds lookup, header-only validation (D-216) | `safe_channel_stem()`, `read_level()`, `read_time_bounds()`, `write_times()`, `columns_intact()`, `ExternalArray`, `InPlaceChannel` |
| `engine/segmented_media.py` | A joined camera's trial files read as one video from a manifest, each file at its `Segment.start` so gaps stay; `PyAVReader(path)` returns a `SegmentedReader` for `*.segments.json` and `manifest_size_bytes()` sums distinct underlying segment files (D-216, D-217) | `SegmentedReader`, `manifest_size_bytes()`, `read_manifest()`, `write_manifest()` |
| `engine/in_place_import.py` | Import a binary source without copying its samples: one pass over the file's rows builds every channel's levels (D-216) | `build_in_place()` |
| `loaders/neo_in_place.py` | Open Ephys (neo raw buffers) offered in place; clock checked against every sample number (D-216) | `in_place_channels()` |
| `loaders/nwb_in_place.py` | Contiguous, uncompressed, local NWB series offered in place (D-216) | `in_place_series()` |
| `engine/cache_size_worker.py` | Off-thread measurement of the cache folder for the status-bar readout (D-215) | `CacheSizeWorker` |
| `ui/feedback/cache_indicator.py` | Status-bar `Cache: 1.2 GB` beside a `⋯` holding the File → Cache actions (no one-click delete, D-244); re-measured when every other job has finished, never polled (D-215) | `CacheIndicator`, `format_size()`, `is_measuring()` |
| `engine/export_worker.py` | Off-thread region stats / data slice / clip / snapshot | `RegionStatsWorker`, `DataExportWorker`, `SnapshotWorker` (takes a `SnapshotFigure`), `ReaderReference` |
| `engine/video_worker.py` | Off-thread video probe before native pane creation | `VideoOpenWorker` |
| `loaders/aol_session_loader.py` | AOL MP4/AVI folder detection + manifest (pose, encoder, per-frame times). Uses exact stems and shared median camera start; cross-checks the timing report without blocking partial loads (D-202) | `is_aol_session()`, `build_manifest()`, `AOLManifest`, `AOL2DTrack` |
| `loaders/aol_eks_loader.py` | AOL 3D EKS CSV; frame-indexed x/y/z triplets | `AOLEksLoader` (`read_all_chunks` is the bulk API) |
| `loaders/aol_encoder_loader.py` | AOL encoder log; seconds-since-midnight, midnight-unwrapped (D-045). `encoder_velocity` is shown; `encoder_angle` stays loaded but hidden by default for the wheel prop (D-112, D-202) | `AOLEncoderLoader`, `ANGLE_CHANNEL` |
| `loaders/aol_metric_loader.py` | Extracted per-frame optical-flow/MI MAT files (`docs/formats/avialsync_data_schema.md`); frame-indexed, no `role` — plots like any sensor | `AOLMetricLoader`, `ROI_METRIC_FILENAME_RE` |
| `loaders/aol_video_extraction_loader.py` | Video-extraction-toolbox per-camera export: v7.3/HDF5 + JSON sidecar, one channel per (ROI, column). Carries its own time axis, so NOT frame-indexed (D-081). In a session it is timed from the camera start, not from `absolute_times`, which is an hour out against the session's wall-clock axis (D-083) | `AOLVideoExtractionLoader`, `TIME_BASE_CAMERA_START`, `read_sidecar()`, `sidecar_path()` |
| `engine/importer.py` | Background import worker (QThread); emits SourceInspection | `ImportWorker` — signals: `finished(path, cache_dir, channels, bounds, inspection)`, `progress`, `error` |
| `engine/proxy.py` | In-process PyAV 720p all-keyframe proxy generation, published atomically via `artifact_io.publish(kind="proxy")` with source/cache overwrite guards and `on_disk` naming for joined cameras (D-197, D-244) | `ProxyWorker`, `proxy_path_for()`, `needs_proxy()` |
| `engine/sync_worker.py` | Gap-aware event extraction, master-clock reference conversion, cancellable fit, bounded evidence summary (D-201) | `SyncWorker`, evidence specs |
| `engine/plot_page_worker.py` | Cancellable, bounded pyramid page preparation; the UI installs only a current complete page | `PlotPageWorker`, `PlotPage`, `PlotRowRequest` |
| `engine/session_worker.py` | Off-UI-thread session save/load and annotation export (D-046) | `SessionSaveWorker`, `SessionLoadWorker`, `AnnotationExportWorker` |
| `engine/export.py` | Bounded CSV/Parquet data slices, video clip, region stats; Parquet `gap_after` marks a gap following that sample (D-199) | `export_data_slice_csv()`, `export_data_slice_parquet()`, `trim_video_clip()`, `compute_region_stats()` |
| `engine/snapshot.py` | Snapshot figure: tiles, negotiated page width, opaque composition (D-101). Layout is planned once and both the capture and the render use that plan; cameras keep the video grid's arrangement (`plan_grid_layout`, D-209) | `SnapshotFigure`, `SnapshotTile`, `GridCell`, `plan_grid_layout()`, `plan_media_layout()`, `content_width_for()`, `figure_size()`, `render_figure()`, `save_figure()` |
| `ui/main_window.py`, `ui/menus/` | Widget construction, Qt slot wiring, live action identity, and menu builders; `_inspections` dict. Behaviour lives in `ui/controllers/` (D-066, D-148) | `MainWindow`, `build_menus()` |
| `ui/controllers/{window_shortcuts,window_feedback,workspace_layout}.py` | Keyboard action/focus policy, feedback presentation, and workspace geometry via narrow inputs. No application-window import or private facade; real Qt receivers and live instance hooks stay on MainWindow (D-232) | `KeyboardContext`, `KeyboardActions`, `WindowFeedback`, `WorkspaceParts`, `WorkspaceLayout` |
| `ui/controllers/{wheel_state,video_load_state,import_state,session_state}.py` | Typed transient state for wheel gestures, bounded video probes, serial imports, and session metadata. JobManager owns worker lifetimes; these objects hold only queue/capacity state (D-148) | `WheelState`, `VideoLoadState`, `ImportState`, `SessionRuntimeState` |
| `ui/video_pane.py` | Decodes and blits one video; ONE path on every OS (D-075). Seeks are id-tagged so `is_seeking` answers only the newest one (D-084): `DecodeWorker.request(request_id, source_time)`, `frame_ready(request_id, index, pts, rgb)`. `video_size` is a property over `VideoSurface`, not a second copy (D-101). **`chrome_rects()` is the contract overlay labels avoid** — never look chrome up by widget name; the OSD is one compact line unless `overlays/osd_detail` is full (D-174) | `VideoPane`, `chrome_rects()`, `set_osd_detail()`, `set_sync_correction()`, `video_size`, `shows_footage`, `VideoSurface.video_size` |
| `core/video_timing.py` | **The** frame-selection authority — last frame with `pts <= t`. Headless so `engine/` can share it (D-075) | `frame_index_at()`, `adjacent_frame_time()`, `PTS_EPSILON_S` |
| `ui/video_timing.py` | Timestamp rate/readout helpers and pane timing mixin; re-exports the two `core/video_timing.py` selectors `bit_depth_of()` and `format_picture()` give resolution and depth; compact OSD is two lines, time · frame then picture (D-183). | `VideoTimingMixin`, `format_video_osd()`, `frame_interval_at_master()` (replaced `sync_tolerance_at_master()`) |
| `ui/video_overlay.py` | Transparent current-frame tracking paint layer; also the "Fix Tracker" drag surface (D-099). Draws the wheel under the tracking through `ui/wheel_overlay.py`, on its own layers so hiding points does not hide the wheel (D-113) | `PaintCanvas`, `OverlayTrack`, `ResolvedPoint`, `set_wheel_source()`, `set_wheel_visible()` |
| `ui/video_grid.py` | N VideoPanes; persistent visibility; single `QGridLayout`; `_relayout()`; one or two strip panes are sized to their pictures through the layout's margins and column stretches (D-174). `reset_all_views()` is View → Fit All Videos (Ctrl+Shift+0), also a video tools button: every pane to 1.00×, no pan. Fix Tracker and marker/wheel placement are the grid's modes, so a pane built later joins them (D-099, D-112, D-113) | `add_pane()`, `remove_pane()`, `set_pane_visible()`, `visible_panes()`, `set_grid_mode()`, `set_point_edit_mode()`, `set_point_edits()`, `set_marker_place_mode()`, `set_custom_markers()`, `set_reprojection_source()`, `set_wheel_source()`, `custom_marker_at()`; signals `marker_clicked`, `custom_point_moved` |
| `ui/plot_pane.py` | Coordinator for linked pyramid plot rows, presentation, shared X/Y state, and navigator signal. The row stack lives in a `QScrollArea` (`_plot_scroll`); the one control strip below it holds the existing time-span editor and scrolls at compact widths (D-170). Never queries a pyramid: `update_plots()` requests a page from the worker and `_on_page_ready` installs the newest whole (D-201); `shutdown()` stops requests before the window's jobs stop | `load_channels()`, `set_window_duration()`, `set_cursor()`, `set_channel_y_mode()`, `update_plots()`, `shutdown()`, `every_row_drawn()`, `page_ready` |
| `ui/plot_header.py` | One compact plot and time-span control row (D-170) | `PlotHeader.insert_span_control()`, `PlotControlStrip` |
| `ui/plot_row.py` | One channel row's bounded envelope, retained sweep page, gutter, Y state, coverage, and close control. The close tool is transparent until its row is hovered or it has focus; `reveal_row_tools()` decides, the row menu has Hide (D-177) | `ChannelPlot`, `create_channel_plot()`, `apply_channel_palette()`, `fit_channel_y()` |
| `ui/plot_sweep.py` | Review/Sweep/Scope state and shared unit-converting logarithmic time-span control; `set_focus_target()` weakly names the pane that regains focus, avoiding a Qt/Python parent cycle (D-170) | `PlotPresentation`, `SweepWindowControl`, `SweepCurveItem` |
| `ui/plot_interactions.py` | Plot context actions, measurement, annotation, and gap interaction state | `PlotInteractionController` |
| `ui/axis_nav.py` | Per-axis zoom/reset controls and one-axis-at-a-time wheel semantics for a pyqtgraph canvas. **Reset goes to a range the owner declares**, never to auto-range — auto-ranging to the matched subset is what hid a bad fit | `AxisNav`, `NavigableViewBox`, `AxisNav.set_home_range()` |
| `ui/plot_overlays.py` | Bounded page-local overlay drawing and plot context menu helpers | `redraw_annotations()`, `redraw_measure_lines()` |
| `ui/plot_canvas_nav.py`, `ui/plot_crosshair.py`, `ui/plot_modes.py`, `ui/plot_group_canvas.py` | Cursor-anchored `Ctrl`+wheel zoom and middle/`Shift`+left horizontal pan (`PlotCanvasNavigator`), synchronized hover hairlines + inline value pills + on-canvas `Δt`/`Δy` measure badges (`HoverCrosshair`), sticky top pinned rows, and pyramid-backed `Grouped` (per-signal-group overlaid/raster bands), `Overlaid`, and 2D Viridis `Heatmap` modes (`PlotModeCanvas`) (D-252, D-254) | `PlotCanvasNavigator`, `HoverCrosshair`, `redraw_measure_callouts()`, `PlotModeCanvas`, `build_signal_group_bands()`, `toggle_channel_pin()` |
| `ui/pose_overlay_extras.py`, `ui/pose_suspects.py` | Registered 2D/reprojected skeleton limbs (solo-white / dual-pastel comparison), non-overlapping top-left overlay legend (`layout_overlay_legend()`), fading motion trails, low-likelihood point styling, 5× magnifier loupe, calibrated epipolar curves (`core/calibration.py::epipolar_curve`), and off-thread suspect-frame scan/jump via `MainWindow._run_job` (D-251, D-255) | `draw_2d_skeleton()`, `skeleton_comparison_colors()`, `layout_overlay_legend()`, `draw_overlay_legend()`, `draw_motion_trails()`, `style_point_by_confidence()`, `draw_epipolar_guides()`, `draw_magnifier_loupe()`, `epipolar_guides_for()`, `find_suspects_in_cache()`, `jump_suspect_frame()` |
| `ui/ethogram_bar.py` | Configurable `1`–`9` point/bout ethogram hotkeys, `Mark A–B Range` (`Shift+M`), and marker-to-marker navigation (`Alt+←`/`→`) routed through the command bus (D-250) | `EthogramBar`, `mark_ab_range()`, `jump_to_marker()` |
| `ui/panel_detachment.py`, `ui/roi_linking.py` | Non-modal multi-monitor detachment for 3D, Imaging, individual cameras, and secondary inspector pages (`PanelDetachment`, D-249); bidirectional 2P ROI mosaic ↔ plot row linking (`install_roi_linking()`, D-253) | `PanelDetachment`, `DetachedCameraWindow`, `PopOutInspectorWindow`, `bring_onto_screen()`, `install_roi_linking()`, `extract_roi_token()` |
| `ui/tracking_3d_pane.py`, `ui/tracking_3d_controls.py` | Current-pose XYZ projection from cached triplets; orbit/zoom/fit. All tools sit below the scene, aligned with the video tools and using their glyph helpers; there is no top band. Display opens a native popup like camera levels, with labeled skeleton, lines/tubes, numeric thickness and units. Footer height follows font/layout changes and reserves scrollbar height only when needed; very narrow panes retain horizontal access without collapsing videos (D-237). The independent registered `tracking.3d_point_labels` layer is undoable and session-persisted, with the same action in View → Overlays and Display. `Tracking3DCanvas.render_scene(painter, w, h)` owns widget and snapshot painting (D-101). Hand-placed markers are rings; wheels are bars/rims (D-112, D-113) | `Tracking3DPane.set_readers()`, `set_cursor()`, `install_reprojection_action()`, `install_point_labels_action()`, `Tracking3DCanvas.render_scene()`, `set_point_labels_visible()`, `point_labels_visible`, `set_custom_point_source()`, `set_wheel_source()` |
| `ui/transport.py` | Master-time seek bar with Play, glyph step controls, loop and rate (wrapping cleanly into two non-overlapping rows when narrow for the active font/style); Data Streams has a title and font-scaled, vertically scrolling lanes (D-170, D-171). Status forwards to the status bar. `format_master_time()` owns the displayed time mode and epoch (D-020, D-101) | `set_time()`, `set_bounds()`, `format_master_time()`, `status_text()`, `set_source_coverage(source_id, t0, t1, kind, group="")` — a non-empty `group` merges the span into one shared lane (D-083); an empty span at the origin removes it — `set_ttl_events()`, `set_gap_events()`, `set_message_events()`, `set_annotation_markers()`, `set_status()` |
| `ui/inspector_nav.py` | Inspector page rail: icon + label buttons that never elide, scrolling vertically when short; a `QTabWidget`-compatible surface (D-172) | `InspectorNav.addTab(page, label, icon=)`, `currentIndex()`, `setCurrentWidget()`, `button()`, `currentChanged` |
| `ui/feedback/tasks_button.py` | Status-bar Tasks button whose popover hosts the `JobsPanel` (D-172) | `TasksButton.popover` |
| `ui/scrub_bar.py` | Cached coverage, annotation, and loop track under the seek handle; cursor ticks reuse it (D-170) | `ScrubBar.set_track_data()`, `track_build_count` |
| `ui/feedback/status_line.py` | Transient status in the status bar, painted from the current palette with severity labels (D-170) | `StatusLine.set_status()`, `status_text()`, `ink_color()` |
| `ui/sidebar.py` | File management; video/channel visibility; WarningBadge; links to properties panels. Compact cards: kind glyph, eliding name, badge, one `⋯` overflow (Properties, Copy details, Remove); offset/drift behind `card.timing`; one split Open button and a session overflow holding Reset Session (D-175) | `SidebarPane`, `btn_open`, `session_menu_button`, `VideoInfoWidget`, `SensorInfoWidget` |
| `ui/step_panel.py` | Shared guided-step panel: title and progress, one sentence, one primary, a secondary row, flow controls, an overflow whose entries follow their buttons' enablement, More… detail, and a Learn more link (D-176) | `StepPanel.set_primary()`, `add_secondary()`, `add_controls()`, `add_overflow(destructive=)`, `add_more()`, `set_progress()`, `set_learn_more()` |
| `ui/empty_note.py` | What an empty inspector page says fills it, with an optional action-backed button; the button caps its width and elides only its painted label so wider Windows font metrics cannot widen a page past 280 px (D-176) | `EmptyNote.set_action()`, `WRAP_WIDTH_PX` |
| `ui/accessible_views.py` | Accessible interfaces for painted surfaces, answered on query through `QAccessible.installFactory`; plots, lanes, video panes and the 3D view register a describer (D-179) | `register_painted(widget, role, value, detail)` |
| `ui/inspector_dock.py` | The inspector as a `QDockWidget` (left/right, floating, closable) with `QMainWindow.saveState` persistence and the one-time migration of `splitter/horizontal` (D-180) | `install_inspector_dock()`, `restore_dock_state()`, `save_dock_state()`, `inspector_width_from_splitter_state()` |
| `ui/menu_button.py` | `MenuGlyphButton`: a flat glyph push button that pops its own menu, so no platform drop-down arrow is drawn (D-181) | `MenuGlyphButton.menu()`, `show_menu()` |
| `ui/workspace_scroll.py` | Wraps the workspace column so a short window scrolls it rather than raising the window minimum (D-182) | `scroll_when_short()` |
| `core/drift.py` | Clock drift as ms gained per hour: `MS_PER_HOUR`, `rate_from_drift()`, `drift_from_rate()`, `describe_drift()`, and `drift_from_legacy_entry()` for pre-schema-12 sessions (D-184) | `describe_drift()`, `drift_from_legacy_entry()` |
| `ui/drift_spin.py` | `DriftSpinBox`: the drift field in ms/h, with frames or samples per hour in its tooltip (D-184) | `set_sample_rate()`, `set_base_tooltip()` |
| `ui/source_card.py` | Card pieces: `TimingDisclosure` over the card's own spin boxes, `overflow_button`, `open_split_button`, `kind_glyph`, `short_path` (D-175) | `TimingDisclosure`, `short_path()` |
| `ui/source_properties.py` | Collapsible detail for video + sensor sources; copy-as-text (D-020) Video rows include Bit depth, from the decoded frame once one exists (D-183). | `VideoPropertiesPanel`, `SensorPropertiesPanel` |
| `ui/annotations.py` | Markers, and **the** definition of their CSV layout — three copies existed (D-100) | `AnnotationStore`, `Marker`, `marker_rows()`, `write_marker_rows()`, `MARKER_COLUMNS` |
| `ui/import_report.py` | ImportReportDialog — scrollable import stats + "Copy as text" (D-020) Takes `properties=` text and a title, so one dialog shows a source's properties then its import report, with or without an inspection (D-183). | `ImportReportDialog` |
| `ui/time_format.py` | TimeDisplayMode enum + format_time() — single formatting authority (D-020); the number policy: full stop, no grouping, made Qt's default locale at startup (D-173) | `TimeDisplayMode`, `format_time()`, `apply_number_locale()`, `format_number()` |
| `engine/drop_worker.py` | Off-thread drop scanning and AOL session candidate collection | `DropScanWorker` |
| `engine/import_preview_worker.py` | Bounded source prefix for the text import wizard; registered job (D-200) | `ImportPreviewWorker` |
| `ui/import_preview.py` | UI handoff from the bounded preview job to the import wizard | `start_preview()` |
| `ui/recovery_worker.py` | Registered launch-time recovery read, non-modal offer, and periodic untitled-session recovery writes | `start_recovery_check()`, `start_recovery_write()`, `RecoveryReadWorker`, `RecoveryWriteWorker` |
| `ui/tracking_3d_worker.py` | Registered 3D pose preparation and stale-result rejection (D-200) | `start_pose_preparation()`, `Tracking3DPrepareWorker` |
| `loaders/aol_session_loader.py` | AOL session manifest: raw videos, fused per-camera EKS, encoder | `build_manifest()`, `is_aol_session()` |
| `loaders/aol_eks_loader.py` | AOL 2D/3D pose CSV ingest | `AOLEksLoader` |
| `loaders/aol_encoder_loader.py` | AOL encoder log ingest | `AOLEncoderLoader` |
| `loaders/aol_metric_loader.py` | Extracted optical-flow/MI per-ROI MAT ingest | `AOLMetricLoader` |
| `loaders/aol_video_extraction_loader.py` | Video-extraction-toolbox per-camera ROI metric ingest | `AOLVideoExtractionLoader` |
| `ui/video_overlay.py` | Live pose overlay with named markers; resolves each point once for both painting and hit-testing (D-099) | `PaintCanvas`, `OverlayTrack`, `ResolvedPoint` |
| `ui/point_edit_tool.py` | The "Fix Tracker" drag: hit test, grab, clamp, handles. `set_edit_mode()` makes markers draggable and emits `point_moved(PointMove)` — **it never writes the store itself** (D-099). `set_place_mode()` turns a left click into `marker_clicked(x, y)` for marker and wheel placement (D-112, D-113) | `PointEditMixin`, `point_at()`, `set_edit_mode()`, `set_place_mode()` |
| `ui/job_manager.py` | One owner for every background job: labels, watchdog, cancel, abandon-at-shutdown. `announce_after_s` keeps a job that usually ends within frames (a plot page) out of the status bar and Tasks panel unless it outlasts that; it is registered either way (D-201). **Every job now actually goes through it** — the four export registries, the import, the proxy and the video probes were migrated in D-107, and a raw `QThread` in `src/` fails `tests/test_feedback_surface.py` | `JobManager`, `Job`, `JobState`; reached through `MainWindow._run_job` |
| `ui/feedback/notifications.py` | One message shown, the rest queued behind it (D-107). A sticky message is never displaced; a transient success never holds up a failure, and never queues behind another success — only the newest one is kept, so a three-file import is one line rather than eighteen seconds of them (D-134). The waiting count is shown, so a queue is never silent. An optional `on_dismiss` callback is distinct from the named action (D-118) | `NotificationStrip.show_success/show_warning/show_error()`, `clear()`, `clear_all()`, `pending_count` |
| `ui/app_settings.py` | The one place the `QSettings` store is opened, in `QSettings.defaultFormat()` so the test and screenshot sandboxes reach it (Phase 9 F-36) | `app_settings()` |
| `ui/design_tokens.py` | Phase 9 spacing, type, density, and button roles; uses Qt font and icon APIs, no stylesheet (D-168) | `SPACE`, `spacing()`, `TypeRole`, `ControlRole`, `apply_type_role()`, `apply_role()` |
| `ui/icon_glyphs.py` / `ui/icons.py` | Original AGPL interface glyphs and palette-aware SVG re-inking (D-169) | `GLYPHS`, `set_svg_icon()` |
| `ui/recovery.py` | App-data recovery snapshot and a fingerprint of the last dismissed offer. Dismiss preserves the snapshot and suppresses that state on later launches; changed work gets a new offer (D-118). The snapshot is always written; only the launch-time bar is a preference, and File → Recover Unsaved Work reaches the snapshot without it (D-133) | `write_recovery()`, `pending_recovery()`, `dismiss_recovery()`, `clear_recovery()` |
| `ui/feedback/text_dialog.py` | The one modal for text the user asked to see — scrolling, selectable, copyable. Replaced five ad-hoc `QMessageBox`es that disagreed about both (D-107) | `TextDialog`, `show_text()` |
| `ui/feedback/error_presenter.py` | Typed exception → title + cause + named recoveries. `ExportError` is the newest entry; the enumeration test fails if a `core/errors.py` type has no presenter | `present()`, `presentation_for()`, `PresentedError`, `Recovery` |
| `ui/ui_heartbeat.py` | Measures UI-thread stalls and reports them | `UiHeartbeat` |
| `engine/player.py` | Playback loop, seek coalescing, A/B. **`stop()` is teardown and halts the only tick that advances the clock; anything meaning "stop but stay usable" calls `reset()`** (D-104) | `set_playing()`, `seek()`, `start()`, `stop()`, `reset()` |
| `engine/display_pipeline.py` | Windows the declared bit depth on the decode thread (WP-9, D-093). **`to_display_array` guarantees a C-contiguous array** — PyAV returns a strided view into a padded plane, which `QImage` cannot borrow (D-102) | `to_display_array()`, `probe_format()`, `build_lut()`, `DisplayLevels`, `SourceFormat` |
| `logging_setup.py` | The one console-logging configuration: level + logger prefix, and each distinct message once (D-103). `AVIALSYNC_LOG_LEVEL`, `AVIALSYNC_LOG_ALL` | `configure_logging()`, `DedupeFilter` |
| `ui/pane_proportions.py` | Holds each splitter pane's share of the window across a resize; first-run defaults are ratios, not pixels. `MainWindow._apply_empty_layout` pins the plots and Data Streams to their minimum while nothing is loaded and restores the held ratios with the first recording; `save_geometry` never saves that empty layout (D-127) | `PaneProportions`, `fractions()`, `distribute()` |
| `ui/recent_files.py` | Recent-session list in QSettings — kept out of `core/` (rule 2) | `add_recent()`, `get_recent()`, `clear_recent()` |
| `ui/offsets_panel.py` | Stub — offset editing stays in `VideoInfoWidget.offset_spin`; not filled by D-020 | — |
| `ui/readout_panel.py`, `ui/readout_widgets.py`, `ui/channel_tree.py` | Unified signal grouping across `Sources` (`active/total` badges + dense/hidden auto-collapse), `Plots`, and `Values`: `ReadoutPanel` displays only visible channels grouped into collapsible sections (`> 6`-channel banks summarize `μ [min…max]` by default without raw `[sample_idx]` sidebar noise), plus camera frame/time, Δ measurement, and copyable `Text view…` summary (D-254) | `channel_tree_paths()`, `compact_channel_label()`, `update_sources()`, `set_cursor()`, `set_camera_frame_records()`, `textual_summary()`, `display_region_stats()`, `show_delta()` |
| `ui/annotations.py` | Annotation store + list panel — the *user's* editable, exported markers | `AnnotationStore`, `AnnotationPanel` |
| `ui/message_panel.py` | Read-only messages the rig recorded, mapped to master time (D-078). Never merge with `annotations.py`. Filtering hides rows; rebuilding them cost 51-87 ms per keystroke at `MAX_MESSAGES`. `_display_names` extends a source label with parent directories only when two sources share a file name, as two record nodes of one session do (D-085) | `MessageStore`, `MessagePanel`, `MappedMessage` |
| `ui/theme.py` | QPalette + system/dark/light appearance, and the **only** home for a colour literal (D-079, D-106). Imports no pyqtgraph | `apply_theme()`, `load_saved_theme()`, `current_preference()`, `THEME_SYSTEM/DARK/LIGHT`, `system_is_dark()`, `system_accent()`, `on_surface()`, `neutral_on_canvas()`, `evidence_color()`, `status_color()`, `marker_color()`, `loop_pin_color()`, `plot_colors()`, `playhead_color()`, `trace_color()`, `coverage_color()`, `follow_palette()`, `set_bold()`, `set_font_family()` |
| `ui/plot_theme.py` | Applies the live palette to pyqtgraph objects, which do not participate in Qt's palette system (D-106) | `apply_canvas_palette()`, `apply_plot_item_palette()`, `gap_marker_pen()`, `measure_pen()` |
| `ui/splitter.py` | Pane splitter whose boundary is marked along its whole length, not by a 16 px grip in the middle (D-106). Paints inside Qt's handle; no metric changes | `PaneSplitter` |
| `ui/import_wizard.py` | CSV import dialog | `ImportWizard` |
| `ui/diagnostics.py` | Startup probe (hardware-decode support, disk speed) — async daemon thread | `run_startup_diagnostics()`, `probe_hwdec()` |
| `ui/controllers/drop_controller.py` | Drag/drop intake, drop scan, candidate routing (D-066) | `drop_event()`, `start_drop_scan()`, `route_import_candidate()` |
| `core/source.py` | Plugin API v2 ABCs (`PLUGIN_API_VERSION = 2`, D-220): `TimeSeriesSource`, `VideoSource`, `ImagingSource` (D-190), and `SessionSource` for folder layouts (D-068) with optional `scan_together` (D-208) and `find_partner()`; all four name and configure themselves via `_Nameable` (`settings()`/`configure()`). `ChannelInfo.trigger` / `trigger_for` declares trigger wiring; `SessionLayout.warnings` carries what a scan could not lay out (D-085); `TimeSeriesSource.pose_roles()` offers direct-import 2D/3D uses (D-132) | `PLUGIN_API_VERSION`, `ImagingSource`, `SessionSource`, `SessionLayout`, `SessionItem`, `ChannelInfo`, `VideoSource.exact_time_mapping()` |
| `ui/controllers/cache_controller.py` | File → Cache: delete this trial's cache, all cache, or trim unused entries to 10 GB / 30 days; deletion closes and restores a loaded trial, while trim protects it without reimporting (D-160, D-199) | `delete_trial_cache()`, `delete_all_cache()`, `trim_cache()`, `show_cache_folder()` |
| `ui/controllers/timebase.py` | Master zero's placements and the time display mode: `SessionTimebase` (base offsets, declared source epochs, trial spans, mode) held as `window.timebase`, plus the adopt/declare/publish/trial/time-mode functions behind MainWindow's delegators. Reads no private window field (WINDOW_COMPOSITION_PLAN A1) | `SessionTimebase`, `declare_base_offset()`, `publish_session_epoch()`, `set_time_mode()` |
| `ui/controllers/appearance.py` | Window title with Qt's modified marker, saved-state marking, and the theme/font-size menu handlers; the menu groups are passed in, so it reads no private window field (WINDOW_COMPOSITION_PLAN A2) | `update_window_title()`, `mark_session_saved()`, `cycle_theme()` |
| `ui/controllers/proxy_controller.py` | Proxy generation for the selected camera as a registered job; JobManager alone holds the worker. Moved verbatim from MainWindow with its private accesses in the baseline (D-248, WINDOW_COMPOSITION_PLAN A3) | `generate_proxy()`, `on_proxy_finished()`, `on_proxy_error()` |
| `ui/controllers/point_edit_controller.py` | Fix Tracker mode, finished drags as undoable commands, locating/revisiting/restoring a correction from the Changes panel. Persistence stays in `corrections_controller` (WINDOW_COMPOSITION_PLAN A6, D-248) | `toggle_point_edit_mode()`, `locate_correction()`, `revisit_change()` |
| `ui/controllers/identity_review.py` | The Fix Identities dock: building and wiring it, applying/removing a swap at the playhead, new groups, debounced braid jobs, and the identity lane. What it shows is `identity_view`; persistence is `identity_controller` (WINDOW_COMPOSITION_PLAN A7, D-248) | `open_identity_panel()`, `refresh_identity_panel()`, `refresh_identity_lane()` |
| `ui/controllers/alignment_controller.py` | Alignment by hand and by evidence: one-frame nudges, alignment badges, trigger evidence files and their read jobs, camera re-mapping with drift, trigger restore on session load, and opening the wizard (WINDOW_COMPOSITION_PLAN A8, D-248) | `nudge_alignment()`, `open_trigger_evidence()`, `open_sync_wizard()` |
| `ui/controllers/sources_controller.py` | Loaded sources after import: removing a video or sensor, re-mapping a sensor, channel/group/tracking/video visibility as undoable commands, and which camera an untargeted action means (`focused_video_path`) (WINDOW_COMPOSITION_PLAN A9, D-248) | `on_video_remove_requested()`, `on_sensor_mapping_changed()`, `focused_video_path()` |
| `ui/window_wiring.py` | Construction-time signal wiring moved verbatim from `MainWindow.__init__`: annotations, the Sources sidebar, transport/toolbar/pane gestures. Order is load-bearing where two slots share a signal (WINDOW_COMPOSITION_PLAN A10) | `connect_annotations()`, `connect_sources()`, `connect_transport_and_panes()` |
| `ui/controllers/session_controller.py` | `.avv` save/load/restore, geometry, autosave, recent files. Also the recovery snapshot's UI side: `note_pending_recovery()` holds what a launch found, `offer_pending_recovery()` posts the opt-in bar, `recover_unsaved_work()` is the File command, `forget_pending_recovery()` drops the held offer beside every `clear_recovery()` (D-133) | `build_session_state()`, `restore_session()`, `start_session_save()` |
| `ui/controllers/export_controller.py` | Snapshot, data slice, video clip, annotations, region stats. A clip's A/B loop is mapped onto each camera's clock before trimming | `export_snapshot()`, `start_data_export()`, `start_region_stats()` |
| `ui/snapshot_capture.py` | UI-thread capture for the snapshot figure (D-101): cameras rendered as their panes draw them at one shared scale and placed by grid position, letterbox left empty, zoom readout moved to the caption (D-209), the 3D pose re-projected, the whole channel stack rather than the scroll viewport | `capture_figure()`, `capture_pane_figure()`, `capture_video_tile()`, `capture_plot_image()`, `plot_aspect()` |
| `ui/controllers/video_controller.py` | Bounded concurrent probes; serialized pane build (D-040); validates and installs loader-declared per-frame mappings (D-072) | `load_video()`, `create_video_pane()`, `_declared_exact_mapping()`, `MAX_VIDEO_PROBES` |
| `ui/controllers/import_controller.py` | Time-series import queue; pose → overlay/3D routing (D-046) | `start_data_import()`, `on_import_finished()`, `register_tracking_source()` |
| `loaders/csv_loader.py` | polars CSV ingest; epoch/time-of-day/datetime, euro-decimal, sentinel, BOM | `CSVLoader` |
| `loaders/tracking_loader.py` | DeepLabCut / LightningPose CSV loader, single- and multi-animal; flat headers per point/coord via `core/pose_header.py` (D-136) | `TrackingLoader` |
| `loaders/neo_loader.py` | **The ephys ingest path for acquisition formats** (D-070; NWB files are read by `nwb_loader`, D-188). Per-stream selection via `config["stream_id"]`; `config["root"]` separates cache identity from what neo opens; `read_all_chunks` bound only when one clock spans the selection (D-071); TTL edges become a square wave, empty event channels are skipped. **Trap:** `get_io` sniffs extensions, so an unparseable path returns an *unrelated* reader rather than failing — the probe's exception is the true cause and is kept (D-085) | `NeoLoader`, `safe_channel_name()` |
| `loaders/nwb_format.py` | Scans NWB 1.x/2.x HDF5 and Zarr v2/v3 (D-188, D-189). Recognises a `TimeSeries` by structure (`data` + `timestamps`/`starting_time`), including extension types; NWB 1.x uses `acquisition/timeseries` and may declare version/epoch as datasets. `object_path`/`split_object_path` name an object inside a file, Zarr folder or remote link | `scan()`, `FileContents`, `SeriesInfo`, `open_file()`, `object_path()` |
| `loaders/nwb_storage.py` | Read-only HDF5/Zarr adapters and DANDI range streams. A persistent `.nwb-link` outside the derived cache names the remote asset, so session restore uses the normal path route. Old hdmf-zarr v2 object-array fill metadata is corrected in memory | `create_remote_link()`, `open_remote()`, `open_zarr()`, `remote_url()` |
| `loaders/nwb_read.py` / `nwb_types.py` / `nwb_text.py` | Slices of samples, frames, intervals and spikes from an open file (`data × channel_conversion × conversion + offset`); type ancestry from the file's cached specifications; HDF5 text as `str` | `read_values()`, `read_times()`, `type_ancestry()`, `is_a()` |
| `loaders/nwb_loader.py` | Every time series, interval and unit in a file as one source, imported as **channel groups** (one per series, its own clock, one stored timestamp array). Intervals become 0/1 on a regular grid; spikes become exact-time pulses; trial rows and annotations become messages | `NWBLoader`, `interval_grid()`, `spike_pulses()` |
| `loaders/nwb_imaging.py` | One imaging series as video: a lossless FFV1 MP4 proxy in the cache, presentation times = NWB timestamps. Works from HDF5, Zarr or a DANDI link; encoding is atomic and reports progress | `NWBImagingSource`, `default_imaging()`, `proxy_origin()` |
| `loaders/nwb_stack.py` | Opens an NWB image series in the 2P viewer and slices one raw plane per request, including from Zarr and DANDI streams; the session scanner chooses this path by default. A photon series' third frame axis is depth (asks `z`), never channels | `NWBStackSource` |
| `loaders/nwb_session.py` | Lays out an NWB file, Zarr store or DANDI link as a session: time series and each imaging series, plus local external videos; every item on the file's reference time | `NWBSessionSource` |
| `loaders/open_ephys_format.py` | What neo does not model: recording discovery (`structure.oebin`), the software-time epoch, and the rig UTC offset derived from the local session directory name (D-070). Also reads event **prose**, which neo models badly — per-stream timestamp rule, and `"U"`/`"S"` text alike (D-085) | `find_recordings()`, `anchor_epoch()`, `recording_utc_offset()`, `stream_folder_names()`, `read_messages()`, `event_stream_defects()`, `EventStreamDefect` |
| `loaders/open_ephys_legacy.py` | The **original** `.continuous` format's `messages.events`, which neo filters out by name and never implements. Plain ASCII, no 1024-byte header. **Traps:** the rate comes from the `start time:` line, never the 1 MHz `Software time:` one; times are `stamp / rate` with no rebasing on the first sample, matching neo's `_segment_t_start` (D-085) | `is_legacy_recording()`, `read_messages()`, `MESSAGES_NAME` |
| `loaders/open_ephys_session.py` | Lays out a record-node tree plus the cameras beside it on one acquisition clock (D-068) | `OpenEphysSessionSource`, `parse_filename_time()` |
| `loaders/open_ephys_camera.py` | Rig camera timed by its per-frame sidecar rather than the container's nominal rate (D-072) | `OpenEphysCameraLoader`, `read_frame_timestamps()` |

---

## Architecture Rules (violations = rejected PR)

1. Single master clock in `core/timeline.py`. UI and sources NEVER keep independent time state.
2. `core/` is headless — importing it must not import PySide6. Enforced by test.
3. UI thread never blocks. Any operation >30ms gets a worker thread + progress signal.
4. Plotting only via decimation pyramid. Never pass raw full-resolution arrays >100k samples to pyqtgraph.
5. All data sources go through plugin ABCs in `core/source.py`. No format special-casing in UI code.
6. Sync correctness beats frame completeness. Drop frames, never drift. Paused/stepping: exact seeks only.
7. Text data parsed once → binary cache in the per-user cache folder, mmap-read afterwards (D-160).
8. AGPL-3.0-or-later-compatible dependencies only (D-076; PyQt remains banned in favour of LGPL PySide6). New dep requires license named in PR + pip-installable on all 3 OSes with no OS install step.
9. No module >~500 lines; no function >~60 lines. Errors: typed exceptions from `core/errors.py`. Never `except Exception: pass`.

---

## Signal Wiring Map

All connections established during `MainWindow` construction unless noted: its `__init__` runs
the `_init_*` phases in order, and the pure wiring blocks are in `ui/window_wiring.py`.

### Sidebar → MainWindow → subsystems

| Signal | Handler / Target |
|---|---|
| `sidebar.open_video_requested` | `_open_video()` |
| `sidebar.open_sensor_requested` | `_open_data()` |
| `sidebar.video_offset_changed(path, offset)` | `_on_video_offset_changed` → `video_grid.set_offset` |
| `sidebar.video_remove_requested(path)` | `_on_video_remove_requested` → `video_grid.remove_pane` + `sidebar.remove_video` |
| `sidebar.video_visibility_changed(path, bool)` | `video_grid.set_pane_visible` (direct) |
| `sidebar.sensor_remove_requested(path)` | `_on_sensor_remove_requested` → `plot_pane.remove_channels` + `sidebar.remove_sensor` |
| `sidebar.channel_remove_requested(path, ch)` | `_on_channel_remove_requested` → `plot_pane.remove_channel(ch)` |
| `sidebar.channel_visibility_changed(path, ch, bool)` | `_on_channel_visibility_changed` → `plot_pane.set_channel_visible(ch, bool)` |
| `sidebar.grid_mode_changed(bool)` | `video_grid.set_grid_mode` (direct) |

### Transport → Player → subsystems

| Signal | Handler |
|---|---|
| `transport.play_toggled(bool)` | `player.set_playing(bool)` |
| `transport.seek_requested(t, exact)` | `player.seek(t, exact)` |
| `transport.rate_changed(float)` | `player.set_rate(float)` |
| `transport.frame_step_requested(int)` | `player.step_frame(int)` |
| `transport.ab_loop_changed(t_in, t_out)` | `player.set_ab_loop` AND `_on_ab_loop_changed` (readout stats) |
| `transport.annotate_requested` | `_on_annotate_requested()` |
| `transport.snapshot_requested` | `_export_snapshot()` |
| `transport.fullscreen_requested` | `_toggle_fullscreen()` — toggles fullscreen of first pane or active pane |
| `transport.jump_requested(float delta)` | `_on_jump_requested(delta)` → `player.seek(t + delta, exact=True)` |
| `transport.reset_zoom_requested` | `plot_pane.reset_zoom()` |
| `video_grid.pane_right_clicked(path, QPoint)` | `_on_pane_right_clicked` → context menu: fullscreen / snapshot / properties / copy frame info |
| `plot_pane.annotate_at_requested(float t)` | `_on_annotate_at_requested(t)` → `annotation_store.add_point(t, ...)` |

### PlotPane / Player → downstream

| Source | Target |
|---|---|
| `plot_pane.sources_changed(readers)` | `readout_panel.update_sources` + `video_grid.set_tracking_readers` |
| `plot_pane.sources_changed(readers)` | `tracking_3d_pane.set_readers` for complete XYZ triplets |
| `video_grid.marker_clicked(path, x, y)` | `MainWindow._on_marker_clicked`: a wheel being placed or checked takes it (`wheel_controller.on_clicked` returns True), otherwise `custom_marker_controller.on_clicked` (D-112, D-113) |
| `WheelView.observe` | `MainWindow._on_wheels_changed` → `wheel_display.refresh` (views + Wheel page); `WheelView` reads the shared `PropStore`, and files are queued through `PropsApp.persist` from the mutation target, never by an observer |
| `plot_pane.measure_changed(t_a, t_b)` | `readout_panel.show_delta(t_a, t_b, panes)` |
| `plot_pane.channel_close_requested(channel)` | `sidebar.set_channel_visible(channel, False)` → existing checkbox visibility signal |
| `player._on_tick()` — direct calls | `plot_pane.set_cursor(t)`, `transport.set_time(t)`, and at presentation rate `readout_panel.set_cursor(t)` plus `set_camera_frame_records(video_grid.frame_records_at(t))` via `player._readout_panel` |
| `Player._update_timeline_views(t)` | `tracking_3d_pane.set_cursor(t)` when the optional pane is present |

### Time display mode (D-020)

| Signal | Handler / Target |
|---|---|
| `MainWindow.time_mode_changed(mode)` | `transport.set_time_mode(mode)`, `readout_panel.set_time_mode(mode)`, all properties panels |
| View menu "Time: Relative / UTC / Local" | `MainWindow._on_time_mode_action(mode)` → persists to QSettings, emits `time_mode_changed` |

### Source properties + integrity (D-020)

| Signal | Handler / Target |
|---|---|
| `VideoInfoWidget.badge_clicked(path)` | `MainWindow._show_video_properties(path)` → shows VideoPropertiesPanel |
| `SensorInfoWidget.badge_clicked(path)` | `MainWindow._show_sensor_properties(path)` → shows SensorPropertiesPanel |
| `SensorInfoWidget.report_requested(path)` | `MainWindow._show_import_report(path)` → ImportReportDialog |
| `VideoPropertiesPanel.copy_requested` | copies `as_plain_text()` to clipboard |
| `SensorPropertiesPanel.copy_requested` | copies `as_plain_text()` to clipboard |

### Import pipeline (updated, D-020)

```
_start_data_import(path)
  → ImportWizard.exec()          # CSV only; returns config dict
  → ImportWorker (QThread)        # now also builds ImportReport + IntegrityFlags
      finished(path, cache_dir, channels, bounds, inspection: SourceInspection)
        → plot_pane.load_channels(cache_dir, channels)
        → _update_bounds(t0, t1)
        → sidebar.add_sensor(path, channels)
        → sidebar.set_sensor_inspection(path, inspection)   # populates badge
        → MainWindow._inspections[path] = inspection        # persisted to session v2
```

---

## Known Traps

### UI/UX review fixes (D-243, D-244)

- **`QPainter.drawText` ignores pen width.** Drawing a label twice, the first
  with a 3 px black pen, draws no outline at all: both copies are filled
  glyphs. A halo is `QPainterPath.addText` → `strokePath` → `fillPath`
  (`video_overlay.PaintCanvas._draw_point_label`). Tests that capture
  `drawText` calls must also capture `QPainterPath.addText`.
- **A widget's palette has no resolve mask.** `palette.isBrushSet(Accent)`
  is false through `QWidget().palette()` even when the application palette set
  it, so custom painters fell back to the dimmed `Highlight`.
  `theme._application_accent` reads the application's Accent when the widget
  inherited its Highlight; test colours through a widget, not the app palette.
- **`QTabWidget.removeTab` leaves non-current pages hidden**, and a
  `QSplitter` does not show a hidden child it is given; `sync_layout` shows
  each page after moving it back. A test that only checks `count()` passes
  over a blank dialog.
- **A settings column with the horizontal bar `AlwaysOff` must never be
  scrolled sideways.** `ensureWidgetVisible` does so when the content is wider
  than the viewport; the alignment dialog resets the horizontal value and its
  forms wrap long rows.
- **Match rate is over the overlap** (`SyncFit.overlap_reference_count`):
  reference events the target could have recorded. `paired_of` is the
  denominator to show. Zero means an older record: every event.
- **Frame-step timestamps must survive the seek.** `Player.step_frame` chooses its target before
  pausing and calls `seek(..., exact=True, snap_to_evidence=False)`: exact decoding stays on,
  generic trigger snapping stays off because the selected frame/sample already names its instant.
  Snapping it again to the first camera's trigger can return the current time indefinitely.
  Normal scrub/seek calls keep their default evidence snapping. `VideoPane.activated` forwards
  through `VideoGrid.pane_activated` to the window's source selection; picture/overlay clicks also
  move focus out of editors. Test actual playhead movement on loaded aligned videos, not only
  QAction emission (`tests/test_frame_step_navigation.py`, D-246).
- **Arrow keys belong to frame step** as window shortcuts. A widget that
  wants them while focused accepts `ShortcutOverride` (Data Streams lanes), and
  takes Tab focus only, so a click to seek does not steal them.
- **The import wizard's numeric guess is by decade**: under 1e8 is elapsed
  time, then seconds/ms/µs/ns epochs from 1e8/1e11/1e14/1e17
  (`ui/import_time_check.py`). An epoch format writes its own `time_unit`.
- **Preview and ingest must agree about absolute time.** Zoned ISO text uses
  the `iso8601` parser, not a date/time prefix pattern that leaves `Z` or an
  offset unparsed. `parse_sample_times(..., anchor_date=...)` uses the loader's
  midnight anchor and rollover convention. Non-finite or out-of-range dates
  produce an explanatory preview line. An explicit `epoch_s` overrides a
  conflicting saved `time_unit`, just as the other epoch formats do.
- **A 1 kHz epoch clock is not coarser than 1 ms.** Float subtraction makes its
  largest measured sample interval slightly greater than 0.001 s.
  `core.sync.exceeds` allows at most 1 µs or 0.1% of the requirement (whichever
  is smaller) in the resolution comparison only. Residual, gap and
  extrapolation checks keep their limits. Sampled-clock and visual-pair
  failures carry a `precision_shortfall`, so a result never merely says
  unverified. Manual mode keeps Coverage visible and hides unused Fit details.

### Running versions and populated benchmark work (D-228)

The running module's `avialsync.__version__` labels About, documentation, and
artifact provenance. An editable install can execute 0.1.11 while its installed
metadata still says 0.1.9; reinstalling metadata is not required to report the
code correctly. Release checks separately require package/module agreement.

Plot benchmarks must show their panes and prepare rows from live channels.
`_requested_rows` is a worker-lifetime snapshot and is empty after the worker
finishes; using it to prepare a settled page measured zero rows. Installation
measurements restore the matching targets, and a correctness test verifies the
curve arrays actually change. Resize and paint measurements use visible panes.

### Complete exported mappings (D-229)

`TimeMap.to_record()` serializes the declared offset, effective base offset,
drift reference, and all immutable exact knots. Call it on a worker: converting
a large exact map to lists is not a UI operation. `TimeMap.from_record()`
validates and reconstructs that record without accepting or applying it to a
live source. Offset and drift alone cannot describe exact or anchored mappings.

Provenance v2 includes each source's path and sampled content fingerprint using
`core.cache.source_fingerprint()` and the cache's own algorithm. The sampling
scheme is named explicitly; it is not a whole-file checksum. CSV blocks name
their source id, and Parquet source values use that id. Data exports snapshot
accepted synchronization records, including raw matches and precision facts.

### Cache leases protect other application processes (D-230)

`ImportWorker` and `MaterialiseWorker` acquire delivery pins before emitting
their result. `SourceInspection.cache_pin` and `EditedCache.cache_pin` are
transient ownership, omitted from persisted metadata and equality. Constructing
UI readers clones an existing pin entirely in memory. Plot completion, pose
registration, source removal and shutdown release import delivery pins;
generation adoption releases edited delivery pins even for a stale result.
Cached edited generations are discovered on the materialisation worker; undo
to the already-owned original remains immediate. Never acquire a new native
lease from a UI reader-construction path.

`core/cache_process_lock.py` uses nonblocking shared/exclusive OS locks, without
a dependency or an OS installation step. Coordination files live in the cache
root's `.leases/`, outside source entries. Never unlink them during eviction:
another process could lock a new inode while a reader still holds the old one.

`GenerationPin` shares one OS lease per base entry in this process; edited
generations protect the same base. A published `PyramidReader` holds its pin
until `close()` or collection, and a cold read borrows a pin across disk I/O.
`reopen()` acquires the new generation before releasing the old one. A closed
reader refuses reads until explicitly reopened. Bare fixture directories are
not published entries and retain their ordinary reader behavior.

`CacheManager` owns exclusive leases for its staging folders until commit or
`close()`/collection, so Delete All cannot delete an import still being written.
The owner may read its stage before publication. Reader/writer contention keeps
the previous entry intact and reports the existing "in use" outcome.

### Responsiveness fixtures must isolate prior-test garbage (D-231)

The macOS/Python 3.11 base workflow failed during resize with a 1,015 ms stall.
Full-suite profiling reproduced generation-2 garbage collections taking
0.87–1.06 s to reclaim 100,000+ objects from previous test windows. The workload
fixture now collects that garbage before constructing its own window. GC stays
enabled during every measured interaction; the 500 ms block floor, idle
comparison, tail detector and detector regression fixtures are unchanged.
Never disable GC during measurements or relax the thresholds to hide a stall.

### Coverage includes executable ellipses and strict core types (D-233)

The old coverage exclusion `\\.\\.\\.` removed variadic tuple functions and
array slices from the denominator. Exclude only actual declaration stubs;
`tests/test_coverage_gate.py` measures a real annotated function and ellipsis
slice to prevent recurrence. Core strict options are explicit in pyproject,
including when the whole package is checked in standard mode.
`tools/check_coverage.py` requires every core module in the report and uses raw
line/branch counts, so a rounded 100% cannot conceal uncovered work.

`LazyColumn` rejects fractional indices and unsigned indices that would wrap
into a valid negative index; empty Python-list selection remains supported.
Import delivery pins remain held for unknown plugin roles that fall back to
plot rows, until those rows take ownership. A role's mere truthiness never
means pose registration has finished.

Export provenance preserves virtual NWB/Zarr object paths while fingerprinting
their real container. Directory fingerprints name their tree/metadata sampling
algorithm and have no claimed byte size; an inode's size is not a recording's
size.

`RegularTimes.searchsorted` retains its fast local correction path and falls
back to bounded binary search when repeated float timestamps require more than
four corrections. It agrees with NumPy even when an epoch's precision collapses
many high-rate ticks; NaN still sorts last. A negative stored-unit conversion
reverses pyramid extrema, so `channel_store.read_level` swaps the converted views
without touching raw samples or materialising the source.

Optional point/identity sidecars with unreadable UTF-8 report failure and leave
the recording usable. Malformed group metadata loses only that group; readable
events remain. Infinite frame indices in marker and corrected-pose rows are
skipped alongside other invalid indices. An evicted document save point keeps
the document dirty after all retained commands are undone; only saving or
clearing restores a known clean state.

Tests cover validation, partial recovery, cross-process contention, publication
failure, numerical fit failure and sparse routing. Internal guards are simplified
only where immutable model validation or the caller's construction proves the
alternative impossible (D-233); failing contracts are not excluded from coverage.

### Tested CI and build dependencies (D-234)

`requirements/ci-py3.11.txt` and `ci-py3.12.txt` pin only the project's complete
runtime/dev/docs/build/bundler closure, with maintenance guidance in
`requirements/README.md`. Workflow jobs set absolute `PIP_CONSTRAINT` and
`PIP_BUILD_CONSTRAINT` paths and bootstrap the pinned pip before installing.
Both sets resolve binary wheels for all three OSes; those reports are preflight
evidence, not a substitute for the native six-job matrix. Runtime users keep
pyproject's normal installation ranges and PySide6's `<6.12` ceiling.

Linux/3.12 in both correctness matrices produces coverage JSON and runs
`tools/check_coverage.py`; it requires 80% overall and 100% core lines/branches
using integer counts. Every other matrix member still runs the complete
correctness suite. Docs retain warnings-as-errors, and release distributions,
wheel smoke, all three bundles/installers and native xcb smoke retain their gates.

### Isolated local certification (D-235)

`conda run -n avialsync python tools/certify_engineering.py --output /tmp/avialsync-certification`
generates a bounded 1 GB CSV with `tools.make_fixtures.generate_certification_signal`,
then launches separate application/test processes for cold import + warm
three-camera/four-channel reopening, sixty painted-frame seeks and 4/32/128
populated plot workloads. Raw benchmark JSON and the combined report retain
distributions, maximum delivered heartbeat gaps and process high-water RSS in
decimal MB. Generation occurs outside those measured processes. Fixture shape,
host and offscreen scope must accompany every result; a timer gap is cumulative
event-loop delay, not proof that a particular callback exceeded its budget.

The opt-in module is `tests/benchmarks/test_bench_certification.py`; normal CI
continues to ignore benchmarks. Small generator tests prove timestamp continuity,
sample counts and known signals across chunks. Native-display smoke installs
`xauth` explicitly with `xvfb`: excluding apt recommends also excludes the
authentication helper xvfb-run requires on a clean host.

Tight-loop cursor benchmarks reset only the repaint eligibility timestamp,
so every round exercises the live pixel path and verifies the final position.
The full four-channel tick installs readout readers and camera rows. Resize
storms use sixty actual width changes: calibrating on an initial no-op width
can schedule thousands of expensive resizes. No timing ceiling is increased.

`PlotStackView` defers pyqtgraph link geometry while Qt lays out the complete
row stack, then asks the existing ViewBox links to synchronize once. It restores
pre-existing blocks even after a layout exception. This prevents intermediate
child ranges computed against old geometry and the duplicate work they cause
(D-236); the live links and master span remain the authorities.

ViewBox absence and deleted wrappers do not participate. Guard held objects
with `shiboken6.isValid`; do not enumerate all widgets. Restore original link
blocks again after synchronization because pyqtgraph releases its target's
block unconditionally. Graphics ownership still transfers through
`QScrollArea.setWidget`: assigning an early parent changes an unshown view's
default width, its point budget and its initial decimation level.

Props tests' hidden reader rows use the actual `ChannelPlot` dataclass with
inert graphics. A `SimpleNamespace` missing `page_t0` passed fast local runs
but failed when macOS/3.11 delivered a queued resize refresh during teardown.
`test_hidden_props_readers_survive_a_queued_plot_refresh` forces that event;
never suppress the timer or reduce the inspector's assertions to hide it.

> **Scope note (D-075).** The libmpv-specific traps that used to live here — render-context
> teardown ordering, `mpv.terminate()` join deadlocks, property-observer threading, the
> `wid`-vs-render-API split, the locale bomb, and the missing-library first-run dialog — are gone
> with the code they described. Do not reintroduce them as constraints on the PyAV design. The
> traps that replaced them are the pts-table and frame-selection ones below, plus archive/plans/MIGRATION_PYAV.md.

### 0-fork. Nothing a repaint can reach may shell out, and a miss must be cached

`theme.system_accent` reads macOS's accent preference with `defaults read`. It
memoises the colour in `_macos_accent` **and the fact that it asked** in
`_macos_accent_probed`, because the key is unset on a stock Mac and caching only
successes meant re-forking on every call — from inside `evidence_color` and the
transport painter, so a 128-row zoom spawned processes (D-111). Both names are
cleared together by the two appearance-change handlers, and both need a `global`
in each: assigning without one makes them locals and invalidates nothing.

If you add anything that probes the platform, cache the miss as well as the hit,
and keep `subprocess` out of anything a paint or a range change can reach.

### 0-readonly. Polars hands back read-only arrays; never write into `to_numpy()`

`Series.to_numpy()` is a zero-copy, **read-only** view when the column has no nulls,
and a writable copy when it has some. Code that writes into the result in place
(`values[values == sentinel] = np.nan`) therefore passes on any fixture with gaps and
fails on clean data. That shipped: with the import wizard's default sentinel, every
gap-free CSV failed to import (D-214). Build a new array (`np.where`) or `.copy()`
first, and test with a null-free column.

### 0-columns. A cached column may be computed, not mapped

`PyramidReader.mapped_columns()` and `_load_level` can return `RegularTimes` or
`ScaledColumn` (D-216). They index, slice and `np.searchsorted` like arrays, and
`np.asarray` materialises them. Never `isinstance(x, np.ndarray)`-check a column,
and never compare stored files by name (`_t.npy` may be `_tgrid.npy`): compare
`RegularTimes.as_record()`s, as `tracking_3d_pane._same_time_axis` does. A grid is
only ever accepted when it reproduces every stored timestamp exactly, so values
read through it equal the file's. Hot paths keep their speed by working on the stored
values: `PyramidReader.query` reduces `ScaledColumn.raw` and converts only what it
returns (only when every multiplier is positive), and a single sample is looked
up in a table of every 16-bit value. Do not slice a whole column to read one
value or to reduce it.

### 0-concat. FFmpeg's concat demuxer cannot seek AOL camera AVIs

Tried for joining trials without copying, and reverted (D-216). Without a
`duration` on every entry the list is unseekable (`ESPIPE`); with durations, a
seek into any file after the first returns `EPERM`, because concat rounds the
target to the inner file's 1/230 s ticks to nearest and the bound down. The
symptom is a joined camera that opens and never shows a frame. Join by manifest
and `SegmentedReader` instead, which seek each file on its own.

### 0-menu. A pyqtgraph plot has its own right-click menu unless told not to

`ViewBox.mouseClickEvent` pops up pyqtgraph's menu (View All, Mouse Mode, Plot
Options with Downsample/Average/Transforms, Export…) *before* the scene emits
`sigMouseClicked`, so a handler that shows our menu there opens a second one on top
of it. Every plot we build calls `setMenuEnabled(False)` (plot rows, the evidence
views via `axis_nav.install_menu`) and supplies its own. A synthetic mouse click in a
test does reach this path; check it with a timer reading
`QApplication.activePopupWidget()`, not by patching `QMenu.exec`.

pyqtgraph's `ExportDialog` has no Qt parent: shown from a local it is collected
on return and nothing opens. Use `axis_nav.show_plot_exporter`, which keeps it in
the scene's `exportDialog` slot.

### 0-epoch. A loader declares where its zero is; it never declares a placement

`SessionItem.source_epoch` is the Unix epoch a file's timestamps count from,
and it is the only timing question a loader has to answer. Placement is derived
from it — `session_zero - source_epoch`, in `core/session_time.placement_offset`
— so a loader never computes an offset and never puts one in `config`.

| The file's timestamps are… | It declares |
|---|---|
| seconds from its own first frame (a container) | that frame's absolute instant |
| seconds since midnight (a MATLAB log) | that midnight |
| Unix time already (`epoch_ms`) | `0.0`, or nothing — the magnitude guess finds it |
| something with no known instant | nothing; it keeps its own zero |

Two rules. **It goes in the `SessionItem` field, never in `config`** — config is
hashed into the cache key, and a source's placement must not be able to
invalidate the samples underneath it. And **a declaration is always absolute**:
34526 is equally 09:35:26 and a nine-hour elapsed time, so a session-relative
number declares nothing at all.

`SessionLayout.session_epoch` is where the session puts master zero. It is
separate from `anchor_epoch` and commonly different — an AOL recording measures
its logs from midnight while its master zero is when the cameras started, nine
hours later. The session declares it because deriving it from whichever source
loads first would make the timeline's origin depend on probe timing.

### 0-offset. A source offset has two domains, and mixing them moves things by decades

A source's TimeMap offset is `MainWindow.base_offset(source_id)` — what placed
it against the session zero, near 1.77e9 for anything carrying wall-clock time
— plus the hand correction the sidebar spin box shows. `effective_offset()` and
`user_offset()` convert between them and are the only places that should.

Which domain a value is in follows from where it came from:

| Value | Domain |
|---|---|
| The sidebar spin boxes, `sidebar.sensor_mapping()` / `video_mapping()` | residual |
| `MainWindow._recorded_mappings`, every undo command | residual |
| `pane.time_map.offset`, `plot_pane.set_source_mapping`, `_video_time_mappings` | whole mapping |
| `set_video_coverage(offset=…)`, a saved session's `offset`, `fit.offset` | whole mapping |

The placement used to be a local inside `set_video_coverage`, so nothing
downstream knew a camera had been moved 1.77e9 s to reach master zero. The
pane's TimeMap never heard it (master zero decoded against frames stamped
1.77e9 — "No Footage" everywhere), and the first hand nudge replaced the whole
mapping with the nudge. On the time-series side the placement was handed
straight to a spin box ranged at a day, which clamped it to 86400 s in silence
and then saved the clamp (D-026). Both are covered by
`tests/test_alignment_controls.py`.

### 0-bounds. The master timeline is derived from coverage, never accumulated

`MainWindow._recompute_bounds()` unions the spans registered in the overview
strip. It replaced `_update_bounds(t0, t1)`, which folded each new span into
the running bounds and so could only ever grow: moving a source back to where
it started left the session as long as the widest position it had passed
through. With keyboard tracking on the spin boxes, typing `86400` walked the
session through 8, 86, 864, 8640 and 86400 and kept the last.

Two rules follow. **Register coverage before recomputing** — the strip is the
authority, so it has to hold the new span first. And **a source that goes away
must clear its span** (`set_source_coverage(path, 0.0, 0.0, kind)`), or the
timeline keeps reserving room for it.

### 0-wizard. The alignment wizard is non-modal, and a test cannot `exec()` around it

It used to run under `exec()`, which blocked the window it was asking the user
to judge — so the natural question at a forty-millisecond outlier ("what does
the footage look like there?") could not be asked at all. Rule 11 permits a
modal for a dialog the user asked for; this one declines it, clicking a point
emits `SyncEvidenceView.point_selected`, and `MainWindow._seek_to_evidence`
puts the master clock there.

Two consequences. `MainWindow` holds `_sync_wizard` for the dialog's lifetime:
a non-modal dialog whose only reference is a local dies the moment the opening
function returns. And a test can no longer schedule interaction with
`QTimer.singleShot` and rely on `_open_sync_wizard()` blocking until
`accept()` — it returns immediately, so drive the dialog directly and
`qtbot.waitUntil` on its worker (see `tests/test_ui_exact_sync.py`).

### 0-badge. `ui/quality_badge.py` had no caller in `src/` at all

It was written in Phase 7 to answer "what is worth knowing about this source",
with a "No accepted alignment" finding put there for the purpose, and nothing
ever imported it — `findings_for` and `worst_severity` were reachable only from
`tests/test_error_presenter.py`. The badge that shipped read
`inspection.integrity_flags`, which describes the **file** and structurally
cannot know whether a source has been aligned, so the "data dirty" half of
architecture rule 10 and WP-10's persistent confidence badge were computed and
discarded. `sidebar._render_badge` is now the one renderer; alignment is passed
in rather than read off the inspection, because the same recording is aligned
in one session and not in another. `MainWindow.refresh_alignment_badges()` is
event-driven from the four things that change it — accept, hand-move, remove,
restore — and must never be called on the clock tick: it walks every loaded
source.

### 0-entrypoints. A new plugin group must be added to `_ENTRY_POINT_GROUPS`

`_snapshot_entry_points` reads entry-point metadata on the *calling* thread
because doing it on the warm-up thread segfaulted CPython. It only snapshots
the groups in `_ENTRY_POINT_GROUPS`; a group missing from that tuple falls
through to `entry_points(group=...)` inside `_load_entry_points`, back on the
warm-up thread, which is the exact thing the snapshot exists to prevent.
`tests/test_startup_responsiveness.py` catches it — adding
`avialsync.triggers` to the registry without adding it to the tuple failed
there immediately.

### 0-kind. A `TriggerKind` that does not travel on the spec loses two rungs

`EXACT` and `PIECEWISE` were both fully implemented and fully tested in
`core/` and **neither could ever be selected by the running application**.
`SyncWorker` passed `reconciliation=None` unconditionally, so the strobe test
could not fire; and the kind was a separate constructor argument no caller
passed, so `choose_method` saw `SPARSE_EVENTS` for everything. Every automatic
fit chose between affine and shift whatever the user had declared.

Both are fixed the same way: `EvidenceSpec` carries `kind`, and `SyncWorker`
reads it off the reference (`_kind` is a property, not a stored argument) so
there is one authority for it rather than two that can disagree — a caller that
had to pass it separately could pass a different one. If you add another route
into the fit, carry the spec, not the times.

Related: `_fit_automatically` must have a branch per rung. `EXACT` was being
*selected* correctly and then falling through to the affine proposal unchanged,
so the method was chosen and then discarded — which looks exactly like the
selection being wrong.

### 0-trigger. An external trigger and a frame strobe are not the same evidence

A **trigger** runs DAQ → camera: the DAQ knows when it *asked* for frame N and
not whether frame N happened. A dropped exposure shifts every later frame by
one and the residuals stay beautiful, because the wrong pairs still fit a line.
Counts agreeing means nothing visibly went wrong — a drop plus a duplicate
agree too — so `Reconciliation.exact_mapping_is_safe` is False for a trigger
train however well the counts match. A **strobe** runs camera → DAQ, one pulse
per exposure that happened; that one licenses pairing pulse *i* with frame *i*.

Keep **both edges**. Rising is exposure start and falling is exposure end, so a
strobe gives exposure duration for free and lets a frame be timestamped at its
midpoint — the right instant for a moving subject, and standard in high-speed
behaviour work. `extract_ttl_edges` takes one direction and throws that away;
`triggers.extract_pulses` is what new code should use.

And a rate needs a span to be measured over. `drift_is_identifiable` gates it:
25,920 ms/h across one second is seven milliseconds, indistinguishable from
jitter, while across four hundred seconds it is three seconds and real. A drift
fitted over a span too short to show it is noise in a parameter, quoted to
three decimals — `demote_to_shift` drops it rather than reporting it.

### 0-epoch. Nothing declared a session zero, and two things broke on it

`format_time` has taken the Unix epoch of master-clock zero since D-020 and
falls back to elapsed time when it is 0.0. **No caller ever passed one**, so
the UTC and local time-of-day entries on the time display menu silently did
nothing for every session that has ever been opened. `MainWindow` now holds
`_session_start_time` and pushes it through `_publish_session_epoch()`, which
`_set_time_mode` also routes through — each surface takes the epoch as a
*defaulted* argument, so a mode change that passed only the mode would quietly
reset them to elapsed time again.

The louder half: an `epoch_ms` CSV lands near 1.7e9 while a video's frame times
are `pts * time_base` from a container start of 0, and `_update_bounds` takes a
union. The master timeline became fifty-four years long with two five-minute
islands at its ends, and the correction could not be typed — `_OFFSET_LIMIT_S`
clamps at a day, silently, as Qt spin boxes do. `import_controller` and
`video_controller` now call `window.adopt_session_start()` and apply
`rebase_offset()` **only when the source has no mapping of its own**: an
accepted fit, a wizard offset, or a restored session always wins. The reference
is declared once and never moved, which is the half of NWB's convention that
matters — a reference that shifted when an earlier source arrived would
renumber every timestamp the user had already written down.

### 0-align. A mapping's numbers cannot say how it was made

A hand-typed offset and a three-event fit with perfect residuals are the same
six floats. The sync wizard's manual fallback exploited that: it declared
`matched_count=3` and `max_residual=0.0` purely to clear
`SyncProposal.acceptable`, which needs three matches — and those numbers went
into the `.avv` and came back out as "aligned to X ± 0.0 ms from 3 events", the
most confident thing the reader could say, about the one mapping that measured
nothing. `SyncFit.method` (`AlignmentMethod`) now carries it, and
`SyncProposal.applicable` is deliberately separate from `.acceptable`: a typed
number is applicable because a person chose it and can never be acceptable,
because it has no evidence to be acceptable on. Collapsing those two is how the
fabrication happened. Anything rendering an alignment goes through
`SyncFit.describe()`, which gives each method only the numbers that mean
something for it.

Accepted evidence also goes stale: `_record_mapping_change` now calls
`_supersede_alignment`, because accepting a fit and then nudging the source
five frames used to leave the session reporting the old fit's residual for a
mapping it had stopped using. The record is annotated, never dropped.

### 0-segv. A window the test never registered dies after the tests pass

`tests/test_sync_golden.py` built a `MainWindow`, showed it, closed it, and
never registered it with `qtbot` or destroyed it. `close()` runs `closeEvent`
and so joins the decode threads, but it does **not** destroy the window — that
was left to the interpreter's own shutdown, where it races Qt's, and the
process died with SIGSEGV *after* pytest had already printed "3 passed". Green
run, exit code 139.

`qtbot.addWidget(win)` plus an explicit `deleteLater()` and one
`processEvents()` in the fixture teardown fixes it: destroy the window while an
event loop still exists to destroy it in. If a Qt test file ends in a segfault
with every test passing, look at what its fixtures never destroyed before
looking at the code under test.

### 0-clock. A clock time is not a timestamp

`09:35:40` is nine hours after *some* midnight. `csv_loader._anchor_date_string`
takes the date from the wizard, else from the session's declared
`session_start_time` (which is precisely the date the recording happened on),
else 1970-01-01 — which is not a claim about anything and leaves the samples at
seconds-since-midnight, hours from any source whose clock starts at zero.
`anchor_date_is_a_guess()` reports that last case. `import_controller` puts the
session's start into every import config, so a mixed session does not ask the
user to retype a date the application already holds.

### 0-nav. `qtbot.addWidget` holds its widgets weakly

A helper that builds a `PlotWidget`, registers it with `qtbot.addWidget`, and
returns only its view box has already lost the plot: pytest-qt keeps weak
references, so the widget is collected when the helper returns and the view box
goes with it. The failure surfaces later and elsewhere, as
`RuntimeError: Signal source has been deleted` raised from whatever pyqtgraph
method the test called next — `enableAutoRange` in the case that found this —
which reads like a pyqtgraph bug rather than a lifetime one. Return the widget
from the helper and bind it in the test, even when the test never uses it.

### 0-nav-bis. A pyqtgraph view box receives `QGraphicsSceneWheelEvent`, not `QWheelEvent`

They are not interchangeable: the scene event has `delta()` and `scenePos()`,
the widget event has `angleDelta()` and `position()`. A `wheelEvent` override
typed against `QWheelEvent` passes mypy, works at runtime because the scene
event happens to answer `delta()`, and then raises `AttributeError` on
`scenePos()` the first time anyone scrolls. Synthesise the scene event in tests
(`QGraphicsSceneWheelEvent(QEvent.Type.GraphicsSceneWheel)`), not the widget one.

### 0a. Three UI facts that look like features and are not (Phase 7)
Verified against the tree, not inferred. Each has caused, or will cause, a wrong assumption.
1. **`session_controller.autosave()` writes a recovery snapshot when `window.session_runtime.path is
   None`** (WP-1, D-089). It used to return early there, so the two-minute autosave protected only
   sessions already saved by hand and `closeEvent`'s "always close" contract discarded an untitled
   one silently. Both paths are covered now — the timer and the close — so do not add a "save your
   changes?" gate in front of either; hot exit is what replaced it. The launch half took longer:
   `pending_recovery()` was written with the rest and had **no caller in `src/`** for the whole life
   of the feature, so the snapshot was written faithfully and was unreachable. `MainWindow.__init__`
   calls `session_controller.offer_pending_recovery` now, and there is no Discard button — Dismiss
   keeps the only copy of unsaved work but records its content fingerprint in app data, so the same
   work is not offered at every launch. Changed work gets a fresh offer (D-105, D-118). **The bar
   itself is opt-in and off by default** (`storage/offer_recovery_at_launch`, D-133): every quit
   writes a fresh snapshot and the fingerprint is per snapshot *content*, so anyone working without
   saving got a legitimately new offer at nearly every launch. The snapshot is written and read
   either way — `MainWindow._pending_recovery` holds what the launch found, and **File → Recover
   Unsaved Work** restores it — so do not "fix" a quiet launch by posting the bar unconditionally.
2. **Every layer drawn over video is reachable from View → Overlays** (WP-4, D-090).
   `PaintCanvas.set_point_labels_visible()` and `set_legend_visible()` were toggles with no
   production caller; they are driven by `ui/overlay_registry.py` now. Adding a new overlay means
   adding a registry entry — `tests/test_overlay_registry.py` enumerates the registry against the
   drawn inventory and fails on an unregistered one. Do not write a parallel toggle beside it.
4. **Never import a loader from the UI thread (D-095).** `LoaderRegistry` no longer discovers in
   its constructor — discovery is deferred behind `ensure_discovered()` and warmed by
   `start_warmup()` on a background thread. Constructing a registry therefore has *no* side
   effects; a test that expects `plugin_errors` or `_loaders` to be populated must trigger
   discovery explicitly. Putting an eager import back into `MainWindow.__init__` costs ~470 ms
   warm and over four seconds cold behind virus scanning.
5. **A running QThread must never be destroyed (D-096).** Decode threads are parented to their
   pane, so a teardown wait that times out used to let Qt destroy a live thread —
   "QThread: Destroyed while thread '' is still running", which can abort the process.
   `video_pane._abandon_decoder` detaches and retains it instead, matching `job_manager`'s
   `_ABANDONED`. Do not "simplify" either one back into a plain wait.
6. **`reset_session()` clears every annotation with one sidebar click**, via
   `annotation_store.clear()` and `message_store.clear()`, and still asks for no confirmation — but
   it is undoable since WP-2: it goes through `ResetSessionCommand`, which snapshots the workspace
   (`tests/test_document.py::test_reset_session_is_undoable`). The `window._progress_dialog` it used
   to hold is gone with WP-5. Read the whole function before touching it: it disconnects signals by
   name, and `_session_generation` is what keeps a late async load from landing in the cleared
   workspace.
3. **`to_ndarray(format="rgb24")` performs the 12→8 bit reduction inside swscale**, so a 12-bit
   greyscale frame loses its dynamic range before any UI code sees it. A brightness or levels
   control on the pane would be stretching discarded data, which is why display levels are a decode
   stage: `engine/display_pipeline.py` windows the declared bit depth before conversion (WP-9,
   D-093). Related: `PyAVReader._store` caches `av.VideoFrame` *pre-conversion*, which is what makes
   a levels change a re-conversion rather than a re-decode — do not "optimise" it into caching
   converted output.

### 0a-quater. Four surfaces that existed and were not used (D-107)

Phase 7 built the feedback surfaces; the pre-Phase-7 subsystems were never moved onto them. Each of
these looked done from the module that owned it and was wrong from the window.

1. **`_run_job` is now the only way to start background work.** It was not before: the four
   exports, the CSV import, the proxy builder and the video probes each kept a
   `dict[QThread, object]` on `MainWindow`. Consequences, all user-visible — the Tasks panel listed
   four of nine possible jobs, the activity area's Cancel drove `_active_cancel` which only two
   callers ever set, and `JobManager`'s stall watchdog saw none of the unregistered ones. If you
   are adding a worker, call `window._run_job(worker, label=..., configure=_wire)` and connect your
   result signals **inside `configure`** — the thread is already running when it returns.
   `tests/test_feedback_surface.py::test_every_background_job_is_registered` fails on a raw
   `QThread`, with three named exceptions and their reasons.

2. **Assign your own handle inside `configure`, never from the return value.** `import_controller`
   gates its queue on `window.import_state.active_thread is not None`, and `video_controller` counts
   `window.video_load_state.active_probes` against `MAX_VIDEO_PROBES`. Filling either from `_run_job`'s return value is a
   race a fast job wins: it finishes, its `finished` handler clears the entry, and *then* the
   assignment lands — leaving a stale handle that gates every later import forever, or a registry
   that never fills so the probe limit is never reached. Both now assign inside `_wire`, which runs
   before `thread.start()`.

3. **`ast` column offsets are UTF-8 byte offsets, not character offsets.** This bit during the
   `tr()` wrapping sweep: slicing a Python `str` by `col_offset`/`end_col_offset` is correct only
   for pure-ASCII lines, and every menu label ending in `…` is not. The result is a replacement that
   lands short and splits the line — `addAction(tr("Open Video(s)…")` on one line and `)` on the
   next, twenty times, all of them syntax errors ruff reports as something else. Encode the line to
   UTF-8, slice, and decode back, or match on text rather than offsets.

4. **A widget sweep at construction time sweeps an empty window.** `apply_accessibility` ran once
   from `MainWindow.__init__`, where there are no video panes, no plot rows, no source entries and
   no quality badges, because the application starts empty. The test guarding it asserted
   `apply_accessibility(window) == 0` on a fresh window, which is true whether the sweep works or
   not — a second pass over nothing finds nothing. Anything that walks the widget tree has to run
   again when the tree grows: `_sweep_accessibility` on every source change, and `ShowTimeSweeper`
   on `Show` for dialogs, which do not exist until someone opens one.

### 0a-bis. Ways a theme change silently fails to arrive (D-106)
None of these raise. Each just leaves one surface on the previous appearance, which is
why they survived for a phase apiece.
1. **`pg.setConfigOption` moves nothing that already exists.** pyqtgraph reads those globals
   when an item is *constructed*. Measured: flipping background and foreground left a live
   view's background on `#ffffff` and its axis pens on `#000000`. Any pyqtgraph view must call
   `plot_theme.apply_canvas_palette()` from a `PaletteChange`/`ApplicationPaletteChange`
   `changeEvent`. Three separately-coloured things per axis — `setPen` (axis line, ticks, grid),
   `setTextPen` (tick numbers), and `labelStyle["color"]` (the axis title, which pyqtgraph
   defaults to a literal mid-grey). Setting one and assuming the rest follow is the usual miss.
2. **A pen handed to a graphics item is a literal from that moment on.** Curves, `InfiniteLine`s
   and `LinearRegionItem`s hear nothing about a palette change; re-pen them explicitly
   (`plot_row.apply_channel_palette`). A `paintEvent` that names a colour is the same problem in
   a different shape, and a self-painting widget must also `update()` on the change — Qt only
   repaints its own.
3. **Any stylesheet on a widget detaches it from the palette.** Qt's stylesheet style resolves
   every property the sheet does not mention from the style's defaults, not from the application
   palette. Measured: a label carrying only `font-weight: bold;` resolves `WindowText` to
   `#000000` and renders black ink under a dark palette, while the plain label beside it follows
   both. Use `theme.set_bold()`; where a sheet is genuinely unavoidable (`text-align` on a push
   button has no palette-safe equivalent), name the colour in the sheet and go through
   `theme.follow_palette` so it re-derives.
4. **Palette lightness is not the system appearance.** A style whose palette does not track the
   desktop reports the scheme change and no palette change at all. Ask
   `QStyleHints.colorScheme()` first and fall back to lightness only for `Unknown`. Note that
   `Unknown` is exactly what the **offscreen** plugin answers, so the fallback is load-bearing in
   CI rather than dead code — and `setColorScheme` is inert there too, so never assert on its
   effect in a test. On a real platform it replaces the application palette *synchronously* and
   emits `paletteChanged` from inside itself.
5. **`app.setPalette()` is a one-way door.** `QPalette` carries a resolve mask of which roles were
   set explicitly, and `setPalette` overrides exactly those — so after any explicit palette, Qt
   stops re-deriving `app.palette()` from the platform theme for the life of the process. To go
   back to System you hand the palette back (`app.setPalette(QPalette())` — empty mask, overrides
   nothing), you do **not** re-apply a captured one: a capture taken at that moment *is* your own
   outgoing appearance. That bug shipped and was reported from a running build — Dark→System and
   Light→System did nothing while a fresh launch into System was correct. Refresh
   `_system_palettes` only *after* handing back, never before.
6. **A widget with a stylesheet hears nothing when the application palette changes.** No
   `PaletteChange`, no `ApplicationPaletteChange` — measured — and its own `palette()` keeps the
   colour the sheet pinned even after the sheet is cleared. `follow_palette` therefore listens to
   `app.paletteChanged` and builds from `_inherited_palette`, never from the widget. Its old test
   called `setPalette` on the widget itself, the one path Qt still delivers, and passed while every
   real switch left followed widgets on the launch theme.
7. **Style-supplied ink ignores the palette.** Standard icons are drawn in one fixed colour (black
   on macOS) and `SH_Table_GridLineColor` is a fixed `#141414` under both appearances. Use
   `icons.set_glyph_icon` / `set_status_icon` for button icons and `tables.ThemedTable` for any
   table that shows its grid. On a 2× display paint over a one-pixel grid line with `fillRect`, not
   `drawLine`: a stroked line covers one device row of the two and leaves half the black showing.
8. **Platform palettes can contradict themselves.** macOS's dark palette reports an opaque
   `#989898` `AlternateBase` and its dimmed selection tint as `Highlight`. Read surfaces through
   `theme.surface_color` and the accent through `theme.system_accent`; never read `AlternateBase`
   or `Highlight` directly for custom paint. Rich-text links in a `QTextBrowser` keep the link
   colour they had when the HTML was set — the application has none today; re-set the HTML on a
   palette change if one is ever added.

### 0a-ter. A test that writes real `QSettings` edits the developer's application (D-106)
Thirteen places in `src/` construct `QSettings("AvialSync", "AvialSync")`. A run that exercised the
appearance menu left `theme/preference = light` in the real registry, and the next genuine launch
came up light on a dark desktop — indistinguishable from a broken theme. `tests/conftest.py`
sandboxes storage for the whole process in `pytest_configure` (an ini under a temp dir); do not
remove it, and do not rely on per-module `monkeypatch` of `QSettings`, which only covers the module
somebody remembered. Same family as `isolated_recovery_dir` below.

**That sandbox covered nothing until Phase 9 DS-0.** `QSettings(org, app)` ignores
`setDefaultFormat` and always opens the *native* store, so the suite and the screenshot tools kept
writing geometry, splitter sizes and the inspector page into the real plist/registry. Open the
store only through `ui/app_settings.app_settings()`, which passes `QSettings.defaultFormat()`
explicitly (native in the shipped app, the sandbox's ini under test). `tests/test_app_settings.py`
rejects any other `QSettings(...)` construction in `src/`, `tests/` and `tools/`. The screenshot
tools get the same sandbox, plus the recovery snapshot and cache, from `tools/screenshot_kit.py`
on import (`tests/test_screenshot_isolation.py`).

### 0. Scheduled work that outlives its owner crashes rather than fails (D-062, D-064)
Two variants, one cause. A worker `deleteLater`-ed from a signal its own thread emits is destroyed
*inside* that thread, and `~QObject` then severs its connections while holding one of Qt's 131
pooled signal/slot mutexes before taking the GIL — deadlocking a UI thread that holds the GIL and
waits on a colliding mutex. A zero-delay `QTimer.singleShot` that walks widgets can fire after those
widgets are gone, and `QApplication.allWidgets()` then hands back freed pointers: SIGSEGV, no
traceback pointing anywhere useful.
**Fix:** release a worker from the UI-thread slot that already owns its registry entry, never from
its own `finished`. Run deferred UI work synchronously, or schedule it with the context-object
overload `QTimer.singleShot(interval, owner, callback)`. `shiboken6.isValid` guards a widget you
already hold; it cannot help while the list itself is being built.
`tests/test_worker_thread_teardown.py` fails on any reintroduction.

### 0b-bis. A widget left to the cycle collector dies on whichever thread collects (D-188)
Python's cyclic GC runs on the thread that happens to allocate when a threshold trips -- a pyramid
save worker, an importer, a decoder. A Qt widget kept alive only by a reference cycle is destroyed
there, and a top-level window's destructor (`QWindow::close` → `flushWindowSystemEvents`) waits for
the GUI thread while holding the GIL. If the GUI thread is waiting on that worker, both hang, with
no exception and nothing in the Python stack but a pure-Python frame waiting for the GIL. A widget
embedded with `QGraphicsProxyWidget` *is* a hidden top-level window. Anything that removes one must
`deleteLater()` it (`plot_row.detach_row`), and nothing it owns may hold a strong reference back.
Diagnose with `-o faulthandler_timeout=…` plus macOS `sample <pid>`: the Python dump alone hides it.

### 0b. Building a widget list can free the widgets in it (D-065)
The hole D-064 left open, which later killed a macOS runner. `QApplication.allWidgets()` copies a
pointer list in C++ then wraps the pointers in Python one at a time, and each wrap allocates. An
allocation can trip the cyclic collector; collecting a cycle that owns a parentless widget destroys
it *and its children*; the rest of the copied list still points at them, so the next wrap reads
freed memory. SIGSEGV, not an exception, and `isValid` can say nothing because it needs the wrapper
this step is producing. Timing-dependent, so it fails on one runner and passes on the next.
**Fix:** `theme._live_widgets` takes its snapshot inside `_collection_paused()` and roots it in
`topLevelWidgets()` + `findChildren` instead of the global set. Same coverage — a parentless
`QWidget` is a top-level window — over a few pointers rather than every widget ever made. Never add
a bare `allWidgets()` walk back. `tests/test_theme_tooltips.py` pins both halves.

### 0a. A `QObject` moved to a `QThread` needs an owning Python reference
`worker.moveToThread(thread)` does **not** transfer ownership. With no Python reference the wrapper
is garbage-collected before `QThread.started` fires and `run()` never executes — silently, with no
error. This killed drag-and-drop and session save/load simultaneously.
**Fix:** start every background job through `MainWindow._run_job()`, which keeps the pair in
`self._jobs` until `thread.finished`. Never hand-roll the `QThread(self)` + `moveToThread` dance.

### 0b. Do NOT add the anchor date to AOL encoder timestamps (D-045)
The AOL master axis is *seconds since midnight UTC*: `drop_worker` subtracts the anchor epoch from
video/EKS start epochs, landing them on the axis `_parse_wall_clock` already produces. Adding
`config["anchor_date"]` inside `AOLEncoderLoader` shifts it ~20.6 days out of alignment. Measured on
the reference session: video `[34526.312…34586.502]`, EKS `[34526.312…34586.499]`, encoder
`[34526.082…34586.964]`. `test_encoder_axis_is_seconds_since_midnight` guards this.

### 0c. AOL pose data must not become plot rows (D-046)
One session emits 27 3D channels and ~81 2D channels *per camera* (12 pose files across 3 cameras on
the reference session). Import candidates carry `role="overlay2d"`/`"pose3d"`; `_on_import_finished`
routes those to the overlay / 3D view instead of `plot_pane.load_channels`. 2D goes to the pane for
its own video path only — every camera and model emits `head_bar_x`, so broadcasting paints SideCam
points over FaceCam. 2D carries no `start_epoch` (overlay uses the source's own media clock); 3D does (master time).

### 0c-bis. Overlay data reaches the grid before most panes exist (D-077)
`VideoGrid.set_overlay_tracks(path, tracks)` used to resolve `path` against `self._paths` and return
silently when it missed. That miss is the *common* case on a multi-camera session: panes are built
one at a time (D-040) and opening one demuxes the whole file for its pts table, while the pose CSVs
import concurrently on their own queue. Camera 1's pane exists in milliseconds; cameras 2 and 3 are
still demuxing when their overlays resolve — so every camera after the first was computed correctly,
delivered, and dropped. It reads like a loader or camera-matching bug and is neither: the manifest,
the routing, and `MainWindow._overlay_sources` were all right, which is why the AOL routing tests
never saw it. The grid now retains the tracks per path and applies them in `add_pane`. Do not
collapse that back to a direct lookup — the direct form only works when the data loses the race,
which it always does on a single-camera session.

### 0c-ter. The overlay reads `sample_at`, not `value_at` (D-099)
`PyramidReader.value_at` returns the **nearest** sample; the pane shows the last frame whose pts is
at or before *t* (rule 6, `core/video_timing.py`). Between two frames those disagree, so the overlay
could draw the coordinate belonging to a frame that is not on screen — invisible while it only drew,
wrong the moment "Fix Tracker" has to record *which frame* a drag corrected.
`PaintCanvas._sample()` therefore goes through `sample_at`. It is not a drop-in swap: `sample_at`
clamps into range and ignores the gap mask, both of which `value_at` handled internally, so the
coverage and gap checks are written out explicitly beside it. Deleting either one puts a stale
coordinate on screen at the ends of a recording or across a missing stretch.

An edited-cache generation can disappear after a reader has been pointed at it, or lose one of its
`.npy` files. `PaintCanvas` skips that channel's point and logs the read failure once per reader;
the other points keep drawing, and the channel is retried on later paints so a rebuilt file can
appear again. The loose-reader `value_at` path has the same guard. `paintEvent` always ends its
`QPainter`, including if a different layer raises, so an exception cannot leave Qt's backing store
mid-paint and cascade into native painter errors. `tests/test_fix_tracker.py` renders a canvas with
the exact missing `_v.npy` shape from the field traceback and checks recovery.

That guard is the second line. The cause was `edit_cache.materialise` itself: two rebuild jobs for
the same fingerprint (undoing back to an edit still being built starts a second) both saw no
generation when they started, and the later one `rmtree`d the directory the earlier one had
committed and readers were already painting from. Readers load lazily, so one found `_t.npy` and
then no `_v.npy`. A job now keeps a generation another job committed for the same edits, and an
explicit `rebuild=True` renames each file over its predecessor (manifest last) instead of
deleting the directory first. `tests/test_edit_cache.py` reproduces both.

The likelier path in the field was the base cache itself. A pose file imported at an assumed
frame rate is re-imported as soon as a camera dates its frames, and `CacheManager.commit_cache`
deleted the old entry -- `edited/` inside it, including a build still writing its staging
directory. `commit_cache` now carries `edited/` into the new entry, and each generation's
manifest records the base key it was built on, so `edit_cache.load` rebuilds rather than reuses
it after a re-import. Anything that lives *inside* a cache entry and must outlive a rebuild
belongs in `cache.EDITED_SUBDIR`'s treatment, not in a new sibling directory.

### 0c-quater. A correction never touches the pose file or its cache (D-099)
"Fix Tracker" is a sparse override in `core/point_edits.py`, written to `<pose name>_<ext>_avialfix.csv`
beside the source and applied when the overlay reads a coordinate. Nothing writes the imported CSV
or its cache entry, and nothing may start: the recording cannot be regenerated, the cache
is content-hash keyed and would discard a hand edit on the next import, and undo would stop being a
reversal. `PaintCanvas` emits `point_moved` and does **not** apply it —
`MainWindow._on_tracked_point_moved` puts it through the command bus (rule 14). If you find a canvas
writing to `PointEditStore`, that is the bug. Corollary: plots and the 3D view still show the
model's own prediction, deliberately. The readers are not wrapped.

### 0c-quinquies. Persistence hangs off the mutation, not off the store's observers (D-099)
`PointEditStore` observers are told *which* source changed, and `None` for a bulk replacement, for
one reason: the write path must not echo the read path. Corrections are persisted from
`WindowMutationTarget.set_tracked_point` — the single funnel a drag, an undo, and a redo all pass
through — while `load_source()` (adopting a sidecar as its pose file imports) notifies as a bulk
change and writes nothing. Moving the write onto a plain observer re-saves every file the moment it
is read, which looks harmless until a partially-read sidecar is written back over the whole one.
The `.avv` holds a count per source, never a second copy of the coordinates: two copies that must
agree have no rule for which wins when they do not.

### 0c-sexies. A correction is keyed by sample index, written as a video frame (D-099)
`PointEditStore` keys by **sample index**, because that is what stays put when an offset or an
accepted TimeMap changes *when* a sample is shown. Everything outside the application speaks **video
frame numbers**: the `_avialfix.csv` a person reads, the corrected pose CSV, DLC's labeled data. For
a pose file written contiguously from frame 0 the two are the same number, which is why the
difference stays invisible until someone hands you a file covering only the frames they labelled —
and then every correction lands a hundred frames early. `corrections_controller.frame_for()` and
`index_for()` are the only conversion, and they read the source's own time column, so `adopt()` must
run **after** the source is registered in `_overlay_sources`. `index_for()` returns `None` for a
frame the file does not cover rather than snapping to the nearest row, which would move the point to
another moment entirely.

### 0c-wheel. A wheel is drawn from the frame's time, not the clock's, and never from a file (D-113)
`wheel_display` reads the encoder at the **presentation time of the frame on screen** — the clock
sits anywhere inside that frame's interval and a fast wheel turns visibly within one — and through
the encoder's own plot-row `TimeMap`, never a `TimeMap` rebuilt from `(offset, drift)` (that loses
`t_ref`). Bars are cached per frame index; the paint path only projects them. The calibration is
loaded when wheels are adopted or placed, never while painting. Wheels use the canonical
`_prop.toml` reader; there is no wheel-specific suffix or loader exclusion.

### 0c-custom. Our marker files match the globs that find pose data (D-112)
`_eks_custom_markers.csv` matches the AOL manifest's `*_eks*.csv`, and every marker file is a
DLC- or anipose-shaped CSV the tracking loaders claim. `is_custom_marker_path()` is consulted
beside `is_correction_path()` in `LoaderRegistry.find_best_loader`, the drop scan, and the AOL
manifest. A new place that discovers pose CSVs must consult both, or reopening a session offers
the user's own markers back to them as a fourth camera's tracking.

### 0c-septies. Export writers do not create the folder you typed (D-100)
A missing parent directory means the path has a typo in it; creating it hides the mistake instead of
reporting it, and the error path is what `tests/test_changes_export.py` pins. The single exception is
the retraining set: its new bundle folder contains `labeled-data/<video>/` as part of the training
format, so `dlc_export.write_labeled_data` creates that subtree inside an unpublished stage.
Do not "fix" the others to match. The user copies the bundle contents into a project root (D-198).

### 0c-octies. Do not reach for `QToolButton.setDefaultAction` (D-100)
It is Qt's one-line way to bind a button to a `QAction`, it is the reason rule 15 is easy to obey —
and it exists only on `QToolButton`, which is flatter and differently proportioned than the
`QPushButton`s it ends up sitting beside. The Data Streams header shipped one and it was visibly not
one of its neighbours. `ui/action_button.py::ActionButton` is the replacement: an ordinary push
button that follows the action's text, tooltip, enablement and checked state and triggers it. The
follower is a **bound method** of the button, so Qt drops the connection when the button dies; a
module-level closure over the widget would outlive it and fault on a dead C++ object.

### 0d. `"_eks.csv".split("_")[0]` is `""` — and `"" in name` matches everything
The session-level 3D file names no camera, so substring-matching its leading token bound it to
whichever video came first. Blank tokens are ignored in `_resolve_eks_start_epoch`, which falls back
to the earliest camera start with a log line.

### 0e. A container's declared frame rate is a claim, not evidence (D-072)
`camera_top….avi` on the reference Open Ephys session declares 30 fps CFR / 895.9 s. The camera
actually free-ran at 45.77 Hz and dropped 9 073 of 35 950 exposures, so its 26 877 frames span
785.5 s. Playing it against the ephys drifts 110 s end to end. Correcting the rate to the measured
34.2 fps average still leaves 51 ms RMS and **1.14 s** at the worst frame, because the drops are
spread through the recording. Only the per-frame sidecar fixes it — hence
`VideoSource.exact_time_mapping()`. Do not "simplify" that to an fps override.

### 0f. `*.xml` matches `settings.xml`, two levels above the samples (D-070)
`NeoLoader._find_dataset_root` looked for weak glob signatures before the Open Ephys manifest, so a
record-node tree resolved to the directory holding `settings.xml` rather than to the `recordingN`
that holds the data. `find_recordings()` (manifest-based) now runs first; the glob BFS is the
fallback for formats that have no manifest and stays capped at depth 2.

### 0g. A cache entry is named after its source path *alone*
`CacheManager.get_cache_dir` is `<cache root>/sources/<name>-<digest of the absolute path>` — the
loader and config affect only the invalidation key inside it, not the directory name. Two sources sharing a path therefore take turns
invalidating each other, and each import silently rebuilds what the last one wrote. This is why every
Open Ephys stream is pointed at its own `continuous/<stream>` directory and `NeoLoader` accepts
`config["root"]` for what neo should actually open (D-071).

**D-199 update.** The import key also fingerprints an Open Ephys root's `structure.oebin`; the
source path still names the entry. A warm hit checks expected array sizes and, for new entries, the
recorded modification time of each derived array; older entries retain the sampled-content and base
header checks until they are rebuilt. This keeps fresh wide-channel cache hits bounded without
accepting truncation, replacement, or header edits.
Directory keys walk nested files, while large files sample first/middle/last content; neither is
a whole-file cryptographic checksum. The video decoder and loader share one PTS/keyframe index.
Cache survives a normal close; File → Cache → Trim Cache is the manual 10 GB / 30 day cleanup.
Export worker references must use `ReaderReference.from_reader` so they retain the active edited
generation and exact TimeMap, and keep that generation pinned until the worker lets it go.

### 0g-bis. Two sources from one file need two paths (D-188)
A source is identified by its path in the sidebar, coverage lanes, `_inspections`, `_recorded_mappings`
and the mutation targets. An NWB file's time series and its imaging under the same path were one
source to all of them: one coverage lane, one inspection,
and a nudge to the series' offset moved the imaging. The imaging is therefore named *inside* the file
(`session.nwb/acquisition/TwoPhotonSeries`). That path does not exist on disk; check presence with
`core.source.source_exists`, never `Path.exists()`. The imaging viewer reads planes through
`NWBStackSource`; video-compatible proxy consumers use `VideoGrid.media_path_for(path)`.

### 0h. Cache files are shared inodes — never write to one in place (D-071)
`_finalize_bulk_channels` hard links each channel's `_t.npy` and `_gap.npy` to one staged copy, so a
32-channel stream stores its clock once instead of 32 times (~14 GB → ~7 GB). Everything reads these
read-only via mmap, which is what makes that safe. One in-place write to a committed cache file would
now corrupt every channel of the stream. `os.link` falls back to `shutil.copyfile` on FAT/exFAT and
some network mounts.

### 0i. Nothing derived is written beside a recording; removal proves ownership (D-160)
The cache is one per-user folder (`core/cache.cache_root()`, `AVIALSYNC_CACHE_DIR` overrides; the
suite sets it in `conftest.py` so tests never touch the real one). Staging and backups live in the
same `sources/` folder, so commits stay a rename on one file system. Every entry carries a
`source.json` record; `core/cache_store` deletes only a non-symlink directory directly in
`sources/` that carries it, renaming it to `.trash-*` first so a file Windows holds open leaves the
entry whole. Never add a second way to delete from the cache. Anything a user made — corrections,
swaps, markers, props, accepted sync mappings (`<session>_avv_sync/`) — is not derived and never
goes in the cache; that is what makes "delete the cache folder" a safe instruction.

### 0j. Only the first session of a multi-path drop owns the timeline
`SessionLayout` carries one `anchor_epoch`/`camera_fps` per drop. Two session folders dropped
together used to leave whichever was scanned *last* owning them — arbitrary and silent. First-wins
now, with a log line; every session's items still load. Drop one session at a time to read wall
clock from a specific one.

### 0k. A plugin's display name is the kind of data, never the rig
`Video`, `IMU / Motion Data`, `TTL Events` — a camera is a camera whichever rig recorded it. Two
earlier attempts were wrong: "Rig Camera (sidecar-timed)" named the implementation, and
"Open Ephys Video" named the system for something that is simply a video. Which rig an item belongs
to is the session's business and already sits in `SessionItem.label`.

One reader serves several kinds — every stream of a recording goes through neo — so a reader offers
each kind via `display_aliases()` and the session picks with `SessionItem.kind`. Without it an
18-channel IMU was typed "Electrophysiology Data" purely because neo reads it. A declared kind must
match a label its loader actually offers, or the dialog silently falls back; a test asserts that.

Also fixed here: `SessionSource` now inherits `_Nameable` like the other two contracts, and
`default_display_name` split only after a lower-case letter so it never broke a run of capitals —
`AOLSessionSource` came back as "AOLSession", the very example its own docstring used.

### 0l. A `SessionItem` label is never part of `config`
`config` is hashed into the cache key, so a display label living there would make rewording
a table cell invalidate every cache built with the old wording — gigabytes rebuilt to change a
string. `SessionItem.label` is a separate field; `drop_controller` keys it by path into
`window._session_item_labels` and hands that to `BatchImportDialog`. The candidate tuple stays a
3-tuple: several consumers and any third-party reader of `DropScanWorker.finished` unpack it by arity.

### 0m. "Failed to import CSV" was hardcoded for every loader
`on_import_error` named CSV whatever the format was, so an ephys directory read by the wrong loader
reported a CSV problem and pointed at nothing the user had chosen. It now names the source and the
format that actually failed, from `_import_worker.loader_class.display_name()`.

`CSVLoader` also has to refuse a directory: `path.suffix` alone said yes (a directory can be named
`events.csv`), and polars then raised `IsADirectoryError` — surfacing as a traceback plus an
unactionable dialog. `can_open` returns 0.0 for any directory and `open` raises a typed error saying
so. The dialog offers `Camera TTLs / Events (CSV)` right beside a recording's TTL *directory*, so
this is a click away, not a hypothetical.

### 0n. Combo index 0 is "Skip" — never leave a resolved row on it
`BatchImportDialog` preselects by matching `SessionItem.kind` against a loader's own labels. A kind
matching none of them left `default_index` at 0, which is "Skip / Do Not Load": the user saw the row
listed, left it alone, and it silently did not import. It now falls back to the loader's primary
name and logs. Silent non-import is the worst available failure — nothing reports it.

### 0o. Dropped frames are invisible to the gap mask, by arithmetic (D-074)
`build_gap_mask` flags intervals above 10x the median. One dropped exposure makes an interval of
*two* medians — 43.7 ms against a 218.5 ms threshold on the reference camera, whose largest interval
in 785 s is 43.71 ms. Video also never reaches that code at all: gaps are `ImportWorker`'s, and a
`VideoSource` is not sampled data. Both are correct; the loss is reported as
`VideoMetadata.dropped_frames` / `IntegrityFlags.frames_dropped` instead. The count comes from the
sidecar's **frame counter** — timestamps cannot tell a drop from a slow-down, so never discard that
column as redundant.

### 0p. A shortcut only reaches the playhead if no focused widget claims it (D-059)
Qt offers every key to the focus widget as a `ShortcutOverride` before running a window `QAction`,
and editors accept that offer. `_reserve_playhead_key` ignores the override for Space/arrows/Home/
End/comma/period so the action runs. Letters need a second rule: `J`/`K`/`L` shuttle playback but
are also ordinary text, so `_reserve_letter_shortcut` reclaims them **only** from a field whose own
validator rejects the character — a numeric spin box, or the timecode field. A field that accepts
letters keeps them, or this would eat the first keystroke of an annotation label.

That is why `transport._time_edit` carries a validator: without one it accepts anything, so the
letters looked like legitimate typing. Its character class includes `UTC`, because `format_time`
writes that suffix into the same field — a "no letters" validator would reject the app's own output.

`tests/test_ui_shortcut_reach.py` generates the whole matrix (every focusable widget x every key),
so a control or binding added later is covered without touching the file. It asserts a minimum
number of widgets actually took focus: the first version skipped the test on the first widget that
refused focus and passed while checking nothing.

### 1. No bare `QWidget { }` QSS selector — blacks out video panes
`QWidget { background-color: ... }` in QSS applies to `QOpenGLWidget` too, painting over the GL surface.  
**Fix:** Use QPalette for all theme colours. Application-level QSS changes native control metrics and
can change seek/scrollbar/splitter behavior, so `ui/theme.py` sets no theme stylesheet at all.
The sanctioned way to move what a palette cannot reach — native-drawn scrollbars, check
indicators, combo popups, the window frame — is `QStyleHints.setColorScheme()`, which asks the
same style to render in the other scheme rather than wrapping it in a selector engine (D-106).
It changes colours, not metrics: `tests/test_theme_tooltips.py` pins slider geometry, groove and
handle rects, playback state and plot ranges across a switch.

### 2. `setParent(None)` makes a widget a popup window
Detaches the widget from its parent, promoting it to a standalone window with its own frame.  
**Fix:** To remove from a layout without destroying: `layout.takeAt(index)` + `widget.hide()`. To destroy: `widget.deleteLater()`. See `VideoGrid._relayout()` — uses `takeAt(0)` in a loop, never `setParent`.

### 3. `setLayout()` silently fails if layout already exists
A second `setLayout()` call on a QWidget that has a layout is silently ignored.  
**Fix:** Build the layout once in `__init__`, never reassign. Use a child container widget if a different structure is needed.

### 4. A pts table built by walking packets is in *decode* order
Long-GOP H.264 with B-frames demuxes out of presentation order, so a table built by appending
`packet.pts` is scrambled and every later lookup is quietly wrong.
**Fix:** `PyAVReader._build_pts_table` sorts into display order. `tests/test_pyav_reader.py`
asserts the fixture really does demux out of order, so the guard cannot stop guarding.

### 5. The forward-decode-vs-reseek crossover is measured in frames, never seconds
A fixed 2-second window at 230 fps walks ~460 frames forward where a re-seek costs ~125; that alone
took the 3-cam jump case from 106 ms to 293 ms, over budget.
**Fix:** `PyAVReader._can_reach_by_decoding` compares `target - decoded` against
`target - keyframe + 1`, both in frames. Nothing in that file may be expressed in seconds.

### 6. Video pane needs `WA_StyledBackground = False`
Without it, ancestor QSS may bleed through and paint over the OpenGL surface even when no bare `QWidget` selector exists.  
**Fix:** `VideoPane` calls `setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)` in `__init__`, and `VideoSurface` sets `WA_OpaquePaintEvent`. Do not remove these.

### 7. Drive MasterClock from `time.monotonic()` — never accumulate timer intervals
QTimer fires late under UI load. Accumulating the interval leads to drift.  
**Fix:** `delta = now - self._last_tick_monotonic` where `now = time.monotonic()`.

### 8. *(Historical, pre-D-075 — superseded by 8b below)* Drift correction hysteresis
Libmpv rate/drift hysteresis (`_drift_counts`, `_DRIFT_HYSTERESIS_TICKS`) was removed with libmpv in
D-075; see **8b** right below for the active frame-command rule.

### 8b. Playback commands a frame, never a rate — do not reintroduce drift correction
The old design inferred where libmpv had got to and nudged `mpv.speed` toward the master clock,
which needed a smoothed residual, a hysteresis counter, and a quantised speed grid to stop it
oscillating against its own frame-quantised observable.
**Fix:** none of it exists. Every tick asks each pane for the frame containing master `t`; a slow
pane shows an older frame for a tick and rejoins. `tests/test_playback_smoothness.py` uses a pane
stand-in that *raises* if the player asks it for `set_rate`, `sync_correction`, or friends, so
reintroducing rate control fails loudly rather than silently returning.

### 8c. Per-frame UI work must not scale with the decoded frame rate
`_observe_time` fires once per presented frame per pane. It used to relayout the OSD label and
composite the tracking overlay every time — at six cameras and 120 fps that is 720 UI-thread
repaints a second for text nobody can read that fast.  
**Fix:** `VideoPane._flush_osd_update` is rate-limited to `_OSD_MAX_HZ` (20 Hz, matching
`player._PRESENTATION_HZ`), leading-edge so a paused seek or frame step still paints at once, with
a single-shot trailing timer so the last frame of a burst is never dropped. `PaintCanvas.update_time`
skips the repaint entirely when there are no readers or tracks.

### 8e. The plot scene must not repaint at the tick rate, and stays visually plain
Advancing the sweep state costs 0.23 ms at 16 rows; repainting the scene costs 7.8 ms (14.9 ms at
32 rows), on the same UI thread that must call `paintGL()` for every video pane. Repainting on
every 60 Hz tick consumed 39–74 % of the UI thread and starved video presentation.  
**Fix:** `PlotPane.set_cursor()` still sees every tick, but per-channel item updates are throttled
to `_CURSOR_REPAINT_HZ` (30 Hz) with half a tick of slack; page boundaries and
`set_cursor(immediate=True)` bypass it, and `Player` passes `immediate=force`. Per-tick allocation
is banned in that path (the eraser brush is palette-cached; the page label is only re-set when its
text changes). **Do not add decorative shading to plot rows** — no gradients, shadows, or alpha
tint layers (D-054). The envelope fill between `curve` and `envelope_upper` is data, not
decoration, and stays.

### 8d. `paintEvent` must never query a decoder
`PaintCanvas._video_scale` used to read `mpv.dwidth`/`dheight`, taking the decoder's core lock on
the UI thread inside a paint while the decode threads contended for it (26–34 µs typical, 165 µs
p99, per pane per frame).  
**Fix:** the pane publishes `video_size` once when the file opens and the overlay reads that. The
video surface and the overlay letterbox with the same formula, and
`tests/test_playback_smoothness.py` pins them to the same answer — a divergence would draw tracked
points off the thing they mark.

### 9. polars `read_csv` type inference flips per-chunk
Without an explicit schema, the timestamp column type can change between chunks.  
**Fix (closed in P3.5):** `CSVLoader` derives an explicit schema from the accepted wizard
configuration and carries the last accepted timestamp across batch boundaries (`tests/test_loaders_csv.py`).

### 10. `QImage` does not copy the array it wraps
`QImage(rgb.data, w, h, stride, Format_RGB888)` borrows the buffer. If the array is collected, the
image points at freed memory and the process faults during a repaint rather than raising.  
**Fix:** `VideoSurface` holds `_buffer` alongside `_image` and replaces both together.

### 12. ruff `line-length = 100` — IDE diagnostics at 79 chars are false positives
`pyproject.toml` sets `line-length = 100`. Editor/Pylance red-underline at 79 chars is wrong.
Only `conda run -n avialsync ruff check .` is authoritative.

### 13. `_load_level()` is private — use the bounded read API (D-045)

`PyramidReader` exposes `coverage()`, `sample_count()`, `sample_at()`, `value_at()`, `raw_slice()`,
`iter_raw_chunks()`, and `mapped_columns()`. Every consumer reads through those.
`tests/test_pyramid_read_api.py` parses the source tree and **fails the build** if any module
outside `core/pyramid.py` calls `_load_level`.

`mapped_columns()` returns level-1 mmap **views in source time** on purpose — converting a whole
time column to master time would materialise the recording. Tick-rate consumers convert their
scalar query instead: `reader.time_map.to_source(t_master)`.

### 14. Session v1 → v2 migration: SensorEntry / VideoEntry gain new optional fields
`SourceInspection` data is stored as dict in SensorEntry. When loading a v1 session, these fields
are absent — callers must use `.get()` with defaults, never `entry["inspection"]` (KeyError).
`_inspections` dict in MainWindow may be empty for v1-loaded sources — properties panels must
handle None inspection gracefully (show "—" for all stats).

### 15. Never cache time→pixel positions; map from current geometry at paint time
Overlay widgets (e.g. A/B pins) positioned with `setGeometry()` at event time hold stale pixel
coordinates after the parent is resized. The time→pixel mapping must be a pure function of
`(t, bounds, current groove rect)` called on every resize, not once at pin-set time.  
**Fix:** `Transport.resizeEvent` calls `_repin()`, which recomputes each visible pin's position
from the stored time via `_time_to_frac(t)` + `_ABPin.pin_to_slider()` using
`QStyle.subControlRect(SC_SliderGroove)` against the live slider geometry.  
pyqtgraph gap/measure markers (`pg.InfiniteLine`) are safe — pyqtgraph remaps data coordinates
to pixels via the ViewBox transform on every paint call; no cached pixel positions exist.

### 18. System-key collisions — Ctrl+V and Ctrl+D are reserved (D-022)

Ctrl+V is the system Paste shortcut on all three platforms. Ctrl+D is the browser/dock
bookmark shortcut on macOS/Windows. Binding application actions to these keys means:
- On macOS: the system intercepts Ctrl+V before Qt sees it → Open Video never fires.
- On Windows: QShortcut wins but breaks paste in Qt text widgets in the same window.
- On Linux: behavior varies by WM/toolkit — unreliable.

**Fix (D-022.7):** Open Video → `Ctrl+Shift+V`; Open Data → `Ctrl+Shift+D`.
Never bind Ctrl+V or Ctrl+D to any application action. This is a permanent trap.

### 19. VideoPane right-click: eventFilter, NOT CustomContextMenu policy (D-022)

Setting `setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)` on `VideoPane` does **not**
work: the child surface that draws the video receives the raw mouse events, and the `ContextMenu`
event (type int 82) lands there rather than propagating up through the standard Qt mechanism.

**Fix:** `VideoPane.__init__` calls `self.surface.installEventFilter(self)`. The `eventFilter`
checks `int(event.type()) == 82` (ContextMenu) and emits `right_clicked(event.globalPos())`, then
returns `True` to consume the event. `VideoGrid.add_pane` connects `pane.right_clicked` to
`self.pane_right_clicked.emit(_p, pos)`. `MainWindow` connects `video_grid.pane_right_clicked` to
`_on_pane_right_clicked`, which builds the QMenu. Never remove the eventFilter or switch to
`CustomContextMenu` — the menu will silently never appear.

### 11. Annotation label edits via `markers` property are silently discarded
`AnnotationStore.markers` returns `list(self._markers)` — a copy. Edits to the copy are lost.  
**Fix:** Access `self._markers` directly when mutating. See `annotations.py:_on_label_edited`.

### 16. `type: ignore` is never a shipping mechanism
Silencing a type checker to work around a known crash is forbidden. Only two legitimate uses:
1. **Genuine mypy limitation** — e.g. `**dict[str, object]` unpacking where the dict structure
   is guaranteed by the caller but mypy can't prove it.
2. **Missing third-party stubs** — e.g. an untyped PyPI package with no `py.typed` marker.

In both cases: document the reason in the comment, not just the suppression. Example:
```python
# type: ignore[arg-type]  # dict[str,object] from our own serializer; shape guaranteed
```
A `# TODO: fix later` comment next to `# type: ignore` is a red flag — stop and fix it now.

**Trap that was caught (D-021):** `_on_annotate_requested` accessed `pane.time_map.path`
which was guarded with `# type: ignore[attr-defined]`. TimeMap has no `.path` attribute.
The crash was real, committed, and silently shipping. Fix: `video_grid.frame_records_at()`
is the single authority for frame computation; MainWindow never reaches into pane internals.

### 20. mypy silently ignores malformed override sections
Mypy supports either a module name or a list of names in an override. An
"unused section" note means no checked module matched that pattern; it does
not mean the configuration is invalid. Third-party patterns can legitimately
be unused when checking only core. Core strict options are explicit under
`avialsync.core.*`, and both the strict-core and whole-package checks run.

### 21. QSplitter.restoreState also restores `childrenCollapsible` (D-049)

A layout saved before a collapse policy existed will silently re-enable collapsing when restored,
and can carry a zero-size pane that has no handle affordance left to recover it.
**Fix:** `MainWindow._enforce_splitter_policy()` and `_repair_collapsed_panes()` run *after* every
`restoreState`. Stretch factors alone are not enough either — Qt hands a pane zero pixels when its
sibling's size hint already fills the splitter, which is how the plot area shipped fully collapsed.
Always seed explicit `setSizes` as well.

### 21a. `setSizes` is not a drag — `PaneProportions` only adopts on `splitterMoved` (D-061)

A pane ratio is remembered when the user drags a handle, because `PaneProportions.track` listens on
`splitterMoved`. `setSizes` moves panes without emitting it, so the ratio is *not* adopted, and the
coalesced resize pass (`_pane_resize_timer`, 16 ms after a resize) puts the handle back where the
remembered ratio says. Every programmatic `setSizes` in `MainWindow` is therefore paired with a
`record`/`set_fractions` call — keep it that way when adding one.
The same thing bites tests: a test that arranges panes with `setSizes` is racing that timer, and
whether it wins depends on machine load, which is how
`test_user_splitter_positions_are_honoured` passed locally and failed on CI. Move the handle with
`splitter.moveSplitter(pos, index)` — what `QSplitterHandle` itself calls, signal included — pick
the target from `splitter.getRange(index)` rather than as a fraction (font metrics decide how much
travel a handle has), and run `_pane_proportions.reapply()` explicitly instead of racing it.

### 21b. A large point size does not prove workspace overflow

After the compact 3D footer, Windows/Python 3.11 measured a 393-pixel workspace
minimum inside a 398-pixel viewport at 24 pt (CI run `38676622270`). Fitting is
correct; a test expecting overflow from the point size alone is not. The local
scrolling test constrains its own viewport to one measured text row below the
content minimum when necessary, then retains the window-size, actual-overflow,
scrollbar, and reachable-pane assertions. Do not pad product controls or replace
one guessed font size with another to manufacture the workload.

### 22. Presentation refresh is 20 Hz, not 60 Hz (D-047)

`Player._update_timeline_views` refreshes readout labels and pose sampling at 20 Hz and skips them
entirely while hidden; the clock, plot cursor, and seek bar still see all 60 ticks. A test that
asserts a readout value must pass `force=True` or advance past the interval, or it will read a
stale label. The method takes the caller's `time.monotonic()` value and must never sample the clock
itself — doing so perturbs the tick's drift accounting and broke `test_scrubbing` once already.

### 23. Channel names are not unique — key by `ChannelKey` (D-045)

Two loaded files can both contain `force_z`. Plots, readouts, units, visibility, region statistics,
and export are keyed by `ChannelKey(source_id, channel_id)`. The sidebar already emits
`(path, channel)`; pass both through. `PlotPane` still accepts a bare name for compatibility but
logs a warning when more than one source owns it — do not rely on that path in new code.

### 24. Media subprocesses must splat `no_window_kwargs()` (V-14, D-050)

A windowed Windows build has no console, so every `ffprobe`/`ffmpeg` child gets
a brand new one that flashes and steals focus — four times during a four-camera
load. `runtime.no_window_kwargs()` returns `CREATE_NO_WINDOW` on Windows and an
empty mapping elsewhere. Its return type is a `TypedDict`, not `dict[str, int]`,
so mypy can still resolve the `subprocess.run`/`Popen` overloads through the
splat; changing it back to a plain dict reintroduces 4 mypy errors.
`tests/test_subprocess_no_window.py` fails the build on a new unguarded call.

### 25. `VideoPane.__init__` must build its chrome on every path (V-11, D-013)

A missing-library probe used to `return` before `paint_canvas`/`overlay`/`lbl_name`/
`lbl_osd`/`lbl_no_footage` existed, so every later `set_label`,
`set_has_footage`, or `set_tracking_readers` raised AttributeError — a crash
cascade right after the guided-install dialog. There is no probe and no early
return any more, but `_build_overlay_chrome()` must still run unconditionally:
a pane is fully usable before anything is opened in it. Keep the call where it
is: the QGridLayout stacks by insertion order, so video must be
added before the canvas and overlay.

### 26. AOL sessions load raw video + one fused EKS track per camera

`build_manifest` prefers root `*.mp4` over `labeled_videos/` because the overlay
is drawn live — a rendered copy would show every marker twice and could not be
toggled. `_collect_2d_tracks` keeps only `*_eks.csv` (one per camera); the
`model_N/` contributing predictions are intermediate pipeline output. Pose data
never reaches a plot row: `overlay2d`/`pose3d` roles route through
`_register_tracking_source`, not `plot_pane.load_channels`.

### 26b. AOL extracted-metric MAT files are found by filename, never a fixed folder name

`docs/formats/avialsync_data_schema.md` documents an optical-flow/MI toolbox that externalizes each
`(ROI, metric)` result as a plain `-v6` MAT file, `<roi_id>__<metric>.mat`, under a `data_root`
folder whose *name* is user-configurable (default `<export_filename stem>_data/`, e.g.
`optical_flow_and_MI_data/`). `_collect_extracted_metrics` therefore does not look for a fixed folder
name — it walks the whole AOL session with `rglob("*.mat")` and matches
`ROI_METRIC_FILENAME_RE` (`^(\d+)__(.+)\.mat$`), which `thumbnail.mat` never matches (no
`roi_id` prefix). Do not "simplify" this into a hardcoded `data_root` folder name; a lab that
renamed their `export_filename` would silently stop being detected.

The video_type folder (immediate parent) is resolved back to one of AOL's own camera labels with
the same longest-match rule 2D pose files use (`_match_camera`), since the toolbox's own
sanitization can turn a camera name's punctuation into underscores. Timing reuses the same
per-camera `start_epoch`/`camera_fps` the videos and EKS tracking already use
(`manifest.camera_start_epochs`) — no separate timestamp reconstruction path. Unlike pose data
(D-046), these are ordinary signals: no `role` is set, so they reach `plot_pane.load_channels`
like the encoder trace.

### 26c. Video-extraction exports are v7.3/HDF5 and need the JSON sidecar

The video-extraction toolbox writes `<recording>/video-extraction/<variant>/<Camera>.mat`
plus `<Camera>.metadata.json`. Three things bite here:

- **`scipy.io.loadmat` cannot open it.** MAT v7.3 *is* HDF5; scipy handles v7.2 and below.
  `AOLVideoExtractionLoader` uses `h5py`. The older per-`(ROI, metric)` v6 store that
  `AOLMetricLoader` reads is genuinely scipy-readable -- do not merge the two loaders.
- **Read labels from the JSON, numbers from the HDF5.** MATLAB stores cell/char arrays as
  HDF5 object references to `uint16` arrays, so ROI labels and column names read out of the
  `.mat` need dereferencing and character-decoding. The sidecar carries them as plain JSON
  and is written whenever the `.mat` is, so it is required, not optional -- it is also what
  `can_open` matches on (`tool == "video-extraction-toolbox"`), which is why a MATLAB file
  from another tool in the same tree is never claimed.
- **h5py reports every shape reversed from the MATLAB view.** `metrics/<metric>` is
  `(n_roi, n_col, n_frames)` to h5py and `[n_frames x n_col x n_roi]` in MATLAB. Index it
  as `arr[roi, column, :]`. Test fixtures must be written in the h5py order or they will
  pass against a loader that indexes wrongly.

Two more that are easy to get wrong:

- **The first `MI` sample is NaN in every file** (a frame-difference metric has no
  predecessor at frame 1). Never drop or fill it -- that shifts the whole channel one frame
  against every other source.
- **Channel names become cache filenames verbatim.** The schema suggests `"{roi}/{column}"`;
  `PyramidBuilder` writes `cache_dir / f"{channel_id}_t.npy"` with no sanitisation, so a
  slash is a path separator on POSIX and illegal on Windows. `_safe_label` strips the
  reserved set and names join with `_`.

### 26d. AOL camera timing and microscope trial imports (D-202)

The camera PC writes AVI as well as MP4, and a timing file is paired by exact stem (raw names
may contain underscores). The AOL relative-times rows are the per-frame timing authority. A
declared nominal camera rate is only a fallback when no usable timing file exists; never inject
30 fps for an undeclared session. All camera items use the median first-frame stamp under the
external-trigger assumption. Report mismatches become source warnings and do not reject the
session.

Each microscope trial is one session. Read only `RibbonScan_ROI_*.mat`, the readable timing
fields in `params.mat`, and optional hybrid-mosaic ROI analysis; do not load the other derived
products. Ribbon volumes are assembled in memory into a gutterless mosaic oriented as the lab shows it, and
each displayed frame uses its line-scan midpoint. The analysis cell grid reuses the NWB mask geometry
helper. If no analysis correction exists, index 1 is Green and index 0 Red; a trial's
`green_channel` value wins. `encoder_angle` remains in the source but is hidden by default because
wheel props consume it.

**Trial pairing remains an inference.** The search derives a shared time-zone offset from the
trial folder clock and UTC `STARTTIME`, then accepts only a unique containing/nearby trial. The
user reviews the wall-clock evidence and accepts one grouped mapping command; the camera session
is not re-anchored. The assumption is that both PCs use the same local zone and camera stamps
represent the shared trigger start. No controller code is used, and the pair has not yet been
verified against a real same-session camera/trial recording.

The controller-boundary baseline records the trial controller's narrow dependencies: `_run_job`
registers the search worker, `_mutations` applies the accepted mapping through undo, and the
loaded-sensor map plus video source bounds supply the loaded-state and duration evidence. The
import-finish bound also grows to preserve loader-declared channel visibility while restoring a
user override. Session construction now saves only user changes from the loader's default
visibility, and reset clears the pending pair offer and camera evidence.

**Traps found on the real recordings (D-203).** Every new loader must be in
`core/registry._BUILTIN_LOADERS`: the import review offers only registered loaders, so an
unregistered imaging source was silently defaulted to *Skip* and a restored session could not
find it. The controller stores `STARTTIME`, `line_time` and `summary` as one-element MATLAB
cells; fixtures that write plain datasets passed while every real trial lost its clock (184 s
instead of 10 s). The mosaic analysis keeps `correction_info` as a cell of structs, not a group.
h5py reads MATLAB's column-major arrays transposed, so planes, the tile map and masks are
transposed back to match the lab's figures (tiles 51 rows by 15 columns, numbered across then
down).

**Experiments and the tree (D-204, D-205, D-207).** A trial opens as one source, the
reconstructed tree: `thin_mask.mat`'s `branch_projection` gives each branch's total length,
segments are numbered branch by branch (verified on 12-33-56: mean correlation 0.49 against
0.12-0.15 for any shifted numbering), so branches become columns with their segments stacked;
the lab's analysis map, then a square grid, are fallbacks. An experiment folder places each trial
at its `STARTTIME` (`place_trials` over `core.trials.place`, D-217), imaging and cameras alike,
the time between trials a gap (frames hidden there by `core.trials.FrameGaps`): each camera's per-trial files are
matched to their trial by clock, not name (D-208, below) and stream-copied into one cached
video, each segment from its trial's trigger and trimmed to the trial (verified on real 1440x1080 MJPEG: a 4.351 ms seam against a 4.347 ms frame
period). The trials are `SessionLayout.segments`: a Trials lane in Data Streams and dashed
boundaries on every plot row. Nothing is sized from constants; the 5 ns line tick is checked
against each trial's duration. Channels named Green and Red start in those colours
(`core/imaging_display.default_colors`). With no video loaded, Left/Right step imaging frames,
else samples of the first plot row shown; a click inside the Data Streams page window seeks
(a drag still moves the page).
The import review offers a session-named item only Skip or its own loader and hides
the Use as / Calibration columns unless a row can use them; AOL stacks declare no axis order, so
the viewer's Axes row stays hidden, and the source selector and cards carry session labels (D-206).
The imaging viewer's line ends with the stack's frame rate, the median of the file's own frame
intervals (`imaging_card.frame_rate`), so a stack joined from trials or with a pause still reports
the rate it was acquired at; the card and Properties use the same figure.
Picking an imaging stack that has no data at the playhead seeks to its first frame
(`ImagingPane.seek_requested`).
The import review reuses the window's loader registry (`MainWindow.registry`), which the drop
worker has already discovered off the UI thread; building a fresh one imported every loader on
the UI thread and stalled the first drop of a session for about 0.4 s.

**Cameras by clock, drops together (D-208).** The camera PC names its folders by its own clock
when it arms (`12-21-24`), never by the controller's trial (`12-21-28`), so matching by name
found nothing on real data. `aol_trial_matching.match_cameras` pairs folder, then name, then
clock, then order: the zone comes from the trial folder names against `STARTTIME`
(`derive_utc_offset`, day from the cameras' stamps), the camera-PC skew is the residual most
recordings agree on within `TRIGGER_JITTER_S` (1 s), pairs are one to one and order-preserving
within the match tolerance setting, and a lone leftover recording between two matches goes to
the lone leftover trial there ("order"). Off-trigger recordings (beyond the jitter) keep their
clock offset in `CameraSegment.offset`; `_join` keeps only frames in `[0, length)` of the trial,
and a recording entirely outside its trial is noted and not joined. Traps: match a single trial
against its whole experiment (`aol_microscope_session._context`) -- alone, a trial and its one
camera always agree, which put a camera that started 6.7 s early on the trigger; the joined
sidecar's `start_time` is its first written frame (`_first_instant`), not the first segment's
start. Real data (2026-09-03 experiment_2): skew +0.71 s, 16 recordings 0.50-0.78 s after their
trigger, `12-25-02` -6.7 s, `12-26-57` -15.4 s (order only, outside its trial), `12-20-50` no
trial. `SessionSource.scan_together` lets the drop worker hand a plugin every dropped path
plus `drop_controller.loaded_items` (open sources at their current epochs): several trial
folders join; trials with camera folders pair; cameras onto loaded trials join them where they
sit; trials onto an open camera session shift onto its cameras (`_onto_cameras`). A lone trial
or experiment still goes through `scan`. Several camera folders alone load as their trials
(`_cameras_alone`) or on the camera clock (`aol_camera_recordings.by_clock`), never one camera
session per recording -- that is what a video-only drop of the camera experiment folder did.

### 27. The window must always close; jobs are owned by JobManager (V-09)

`closeEvent` must never `event.ignore()`. It used to, whenever a background job
was running, which trapped the user whenever an ffprobe wedged on a network
share. Shutdown asks jobs to cancel, waits a bounded moment, then closes and
names what it abandoned. That is safe *because* cache commits are atomic — an
abandoned write leaves the previous valid sidecar.

Start background work only through `MainWindow._run_job` /
`JobManager.start(label, worker)`. It labels the job for the status bar, watches
it for stalls, quits the thread when the worker finishes, and can abandon it at
shutdown.

Two traps inside that:
- **A worker's thread must be quit when it finishes.** Without it the event loop
  runs forever, the job never leaves the registry, the status bar stays busy,
  and the still-running QThread makes Qt abort at interpreter exit. `start()`
  wires `finished`/`error`/`cancelled` to `thread.quit()`.
- **Never `QThread.terminate()`.** On a thread blocked in Python it deadlocks
  against the GIL. Abandoned threads are retained instead (module-level
  `_ABANDONED`), because Qt aborts if a running QThread is garbage-collected.
  `drain_abandoned()` exists for tests, which must not leave threads running at
  interpreter exit.

### 28. UI-thread stalls are measured, not guessed (`ui/ui_heartbeat.py`)

`UiHeartbeat` times how late a 100 ms timer actually fires; lateness is
UI-thread blocking by definition. Stalls over 250 ms are logged and surfaced in
the status area. Use it in a test to assert responsiveness rather than asserting
that work "is on a thread" — `tests/test_workload_responsiveness.py` does this
over 32 channels x 200k samples.

Measured there (offscreen, dev machine): cursor tick 0.72 ms against a 30 ms
ceiling, window close 1.9 ms fully loaded, keyframe scrub ~56 ms against the
250 ms budget. These are indicative, not the certification the BLUEPRINT
requires.

### 17. Annotation schema (v3) — per-video frame records

**`Marker` (in-memory):**
```python
@dataclasses.dataclass
class VideoFrame:
    path: str
    frame_index: int
    media_timestamp: float


@dataclasses.dataclass
class Marker:
    t_start: float
    t_end: float | None
    label: str
    color: str
    video_frames: list[VideoFrame]  # one entry per loaded video at mark time
```

**`MarkerEntry` (session file, v3):**
```json
{
  "t_start": 1.5, "t_end": null, "label": "stance",
  "video_frames": [
    {"path": "/cam/left.mp4", "frame_index": 45, "media_timestamp": 1.5}
  ]
}
```

**Schema versions:**
- v1: `{t_start, t_end, label}` — no video_frames  
- v2: same marker schema as v1  
- v3: adds `video_frames: []` to each marker (defaults to `[]` when loading v1/v2)

**Single authority:** `VideoGrid.frame_records_at(t_master)` computes per-pane records.
MainWindow calls it and converts to `VideoFrame` objects — no fps/time_map logic anywhere else.

**Export CSV** (`export_csv(path)`) writes one row per (marker × video):
`label, comment, t_master, video_path, frame_index, media_timestamp`
Plain CSV for DLC/LightningPose retraining pipelines.

---


## Run Commands

```bash
# Install
conda run -n avialsync pip install -e .[dev]

# Run the app
conda run -n avialsync avialsync

# Run with sample data
conda run -n avialsync avialsync open tests/fixtures/sample_session/

# Generate test fixtures (needs ffmpeg in PATH)
conda run -n avialsync python tools/make_fixtures.py

# Tests (offscreen)
QT_QPA_PLATFORM=offscreen conda run -n avialsync pytest -x -q

# Lint + format
conda run -n avialsync ruff check --fix . && conda run -n avialsync ruff format .

# Type check — run BOTH; strict mode applies to core/
conda run -n avialsync mypy --strict src/avialsync/core
conda run -n avialsync mypy src/avialsync

# Performance benchmarks
QT_QPA_PLATFORM=offscreen conda run -n avialsync pytest --benchmark-only

# Release preflight, version commit, annotated tag, and push (tag workflow publishes)
conda run -n avialsync python tools/prepare_release.py 0.1.0b1 --dry-run
conda run -n avialsync python tools/prepare_release.py 0.1.0b1
```

---

## Shortcuts Reference (D-022)

### Playback

| Key | Action |
|---|---|
| `Space` | Play / Pause (via `transport.play_toggled`) |
| `←` | Step back 1 frame (via `transport.frame_step_requested(-1)`) |
| `→` | Step forward 1 frame (via `transport.frame_step_requested(+1)`) |
| `,` | Step back 1 frame (alias for `←`) |
| `.` | Step forward 1 frame (alias for `→`) |
| `Shift+←` | Jump back 1 second |
| `Shift+→` | Jump forward 1 second |
| `J` | Shuttle reverse (starts reverse playback at `-1×` or steps rate up; D-250) |
| `K` | Pause and reset shuttle direction to forward (via `transport.play_toggled(False)`) |
| `L` | Shuttle forward (starts at `1×` or steps rate up; D-250) |
| `Home` | Jump to start |
| `End` | Jump to end |

Time and plot-window editors protect Space while text is being entered. Enter accepts a valid value
and returns focus to the containing playback surface, so the next Space immediately plays/pauses.

### Marking & Pose Review

| Key | Action |
|---|---|
| `[` | Set A/B loop in-point |
| `I` | Set A/B loop in-point (alias for `[`) |
| `]` | Set A/B loop out-point |
| `O` | Set A/B loop out-point (alias for `]`) |
| `M` | Add point marker at playhead |
| `Shift+M` | Mark A–B range as a span annotation |
| `Alt+←` / `Alt+→` | Seek to previous / next annotation marker |
| `1`–`9` | Trigger configured ethogram point or start/stop bout annotation |
| `Ctrl+[` / `Ctrl+]` | Seek to previous / next suspect pose frame (low confidence or jump spike) |

### View

| Key | Action |
|---|---|
| `Ctrl+0` | Reset plot zoom (single QAction authority) |
| `+` | Plot zoom in |
| `-` | Plot zoom out |
| `Ctrl+T` | Cycle theme (System → Dark → Light) |
| `F11` / platform FullScreen | Toggle pane fullscreen (`StandardKey.FullScreen`) |
| `F1` | Shortcuts dialog (`StandardKey.HelpContents`) |
| `?` | Shortcuts dialog (alias) |

### File

| Key | Action |
|---|---|
| `Ctrl+S` / `Cmd+S` | Save session (`StandardKey.Save`) |
| `Ctrl+O` / `Cmd+O` | Open session (`StandardKey.Open`) |
| `Ctrl+Shift+V` | Open Videos… |
| `Ctrl+Shift+D` | Open Sensor/Ephys Data… |
| `Ctrl+E` | Export Snapshot (single QAction authority) |
| `Ctrl+Q` / `Cmd+Q` | Quit (`StandardKey.Quit`, `QuitRole`) |


---

## Performance Budgets (engineering-certified where ★)

★ budgets are asserted in `tests/benchmarks/test_bench_pyramid.py` via
`benchmark.stats["mean"] <= budget` without any multiplier. Run them locally on the intended
engineering machine. GitHub Actions verifies the representative multi-camera/multi-stream workload
for correctness only; it is not a speed authority. Never add per-test multipliers (D-023, D-029).

| Metric | Budget |
|---|---|
| Scrub response (3 cams, exact seek) | ≤ 250 ms |
| Plot pan/zoom frame time ★ | ≤ 16 ms |
| Full populated cursor update per tick ★ | ≤ 2 ms |
| 3D pose sample (128 points) ★ | ≤ 2 ms |
| Cached session open (3 cams + 4×50 kHz) | ≤ 3 s |
| First CSV import 1 GB | ≤ 60 s |
| Pyramid build 180 M samples ★ | ≤ 2.5 s (revised, D-024) |
| Idle RAM, session loaded | ≤ 2.5 GB |
| Any UI-thread callback | target ≤ 8 ms, hard ceiling 30 ms |

The pyramid builder creates the 16× level from raw data, then derives 256× and
4096× levels from the preceding min/max envelopes. This preserves exact envelopes
while avoiding repeated full-resolution passes. Coarse gap masks OR-reduce raw gap
evidence into parent buckets (`_aggregate_gap_mask`) so short raw gaps are never lost
under decimation. The raw gap scan is chunked to avoid a large temporary
timestamp-difference allocation.

### 8f. The pyramid query must fill the point budget, not merely fit under it
Stored levels step by 16. Choosing the first level that fits undershoots by up to that factor: 1 M
samples used to be drawn with 244 columns across a 1400-pixel row, which reads as a jagged zigzag.
The old search also fell through to the coarsest level unconditionally and could return 43 945
points, past the budget and into pyqtgraph.  
**Fix:** `PyramidReader.query` takes the coarsest level holding at least `max_points` (bounding the
read to `<16 * max_points`) and aggregates down to the budget. A window whose raw samples already
fit is returned exact, with `vmin == vmax` and no envelope. Keep one column per pixel: drawing
fewer is the defect, not an optimisation (D-058).

### 8g. Shutdown steps are isolated and ordered; never let one raise skip the rest
Each `VideoPane` owns a decode thread that outlives its widget, so a step that raises before
`video_grid.shutdown()` leaves those threads running and the process never exits — the window
appears to refuse to close.  
**Fix:** every `closeEvent` step goes through `MainWindow._close_step` (log and continue);
`VideoGrid.shutdown()` isolates each pane, and each pane's thread is stopped on a bounded wait.
**Order is load-bearing:** `_build_session_state()` reads `video_grid.panes`, so the autosave and
geometry save run *before* `video_grid.shutdown()` clears them. Running it after wrote a session
with zero videos (D-059).

### 8h. Text editors steal the playhead keys unless they are explicitly reserved
Qt offers every key to the focused widget as a `ShortcutOverride` before running a window shortcut.
`QLineEdit` and `QAbstractSpinBox` accept it for Space/arrows/Home/End — those are the only two of
37 focusable widget classes that do — so one click into the time field or the sweep-length spin box
disabled playback control.  
**Fix:** `MainWindow` is installed as an application-level event filter and `_reserve_playhead_key`
hands those keys back, except to an editor mid-edit (caret keys only, never Space) and never
outside this window. **The filter must be removed in `closeEvent`** — a destroyed window left
installed on the QApplication aborts the process on the next key event (D-059).

### 8i. Never build all plot rows in one call
A row costs ~8-12 ms of Qt widget construction. Building a whole selection at once froze the window
for 128 ms (16 channels) to 550 ms (64) — no drops, no playback keys, no close button. A user
reporting "drag and drop doesn't work" is usually reporting this.  
**Fix:** `PlotPane.load_channels()` queues rows; `_build_pending_rows` builds them in 12 ms slices
with `QTimer.singleShot(0, ...)` between. Traps that cost real debugging (D-060): set a row's X
range *before* `setXLink` (after linking it feeds back and rescales the master); call
`graphics_layout.ci.layout.activate()` before `_configure_shared_x_range` in `_finish_loading`
(pyqtgraph maps links through pixel geometry, and the last row is not laid out yet); do **not**
call `_configure_shared_x_range` per slice (O(rows) → quadratic load). `cancel_pending_rows()` runs
in `closeEvent`. Tests needing every row must call `wait_for_pending_rows()`.

Keeping the worst block near one row's cost needs three more things: stop a slice before the *next*
row would overrun (not after one already has); load each row's pyramid data inside the timed
region; and run completion in its own event-loop turn instead of on the tail of the last slice.
Both deferrals must use the context-object overload `QTimer.singleShot(0, self, slot)` — otherwise
Qt fires into a destroyed `PlotPane` and raises `Internal C++ object already deleted`.

### 29. A built-in loader's dependencies can fail, and that must not be fatal
`_discover()` used to import all six built-in loaders in one plain import block, while every other
discovery path in `core/registry.py` carefully caught failures into `plugin_errors`. Since
`LoaderRegistry()` is constructed in `MainWindow.__init__`, one unimportable dependency was a
traceback before any window existed — a Windows user saw `import neo` raise
`AttributeError: type object 'numpy.ndarray' has no attribute 'ptp'` and got no application at all.  
**Fix:** `_BUILTIN_LOADERS` / `_BUILTIN_SESSIONS` name `(module, class)` pairs and
`_load_builtins` imports each separately, appending failures to `plugin_errors` so
**Help → Diagnostics** names them. A built-in gets no more privilege than a third-party plugin.
Note the built-in list is only the fallback for a checkout without entry points — an installed
entry point re-supplies the same class, so expect two `plugin_errors` rows for one broken loader.

**The environment half of that bug is its own trap.** A conda env is not a virtualenv: it reads
the per-user site-packages (`%APPDATA%\Python\Python312\site-packages`) *before* its own, so a
stale `pip install --user` package shadows the env and pip never revisits it. `quantities` through
0.16.2 reads the `np.ndarray.ptp` method NumPy 2 removed; `quantities>=0.16.3` is now a declared
dependency, but a version floor cannot dislodge a shadowing install — `PYTHONNOUSERSITE=1` does.
When a traceback's paths span two prefixes, trust the paths over the version numbers.

### 30. The Windows `0xC0000005` was inside faulthandler — trigger removed with libmpv
Windows + Python 3.12 full-suite runs died with an access violation (`pytest` exit
`-1073741819`) during tests that build and destroy `VideoPane`s. The native minidump settled it:

```
python312!_Py_DumpASCII            <- faults here, reads [rsi+0x70] with rsi=3
python312!_Py_DumpTracebackThreads
python312!<faulthandler vectored handler>
ntdll!RtlDispatchException
KERNELBASE!RaiseException          <- libmpv raises 0xe24c4a02
libmpv_2!...                       <- on one of libmpv's OWN threads
```

pytest enables faulthandler with `all_threads=True`, which on Windows installs a **vectored**
exception handler — the OS runs it on first chance, for every SEH exception, on whatever thread
raised it. libmpv raised `0xe24c4a02` routinely on its own threads; CPython does not ignore that
code, so faulthandler walked *every* Python thread's frame chain from a thread holding no GIL and
having no thread state, while the owning threads pushed and popped those frames.

**The trigger is gone (D-075):** no libmpv, so no foreign thread raising SEH exceptions during
pane construction. `tests/conftest.py` still re-arms faulthandler with `all_threads=False` on
Windows, retained as cheap insurance rather than because anything is known to need it — PyAV's
FFmpeg does not raise on Python threads the way libmpv did. If Windows CI stays quiet, that guard
is a candidate for removal; check the git history here before deleting it, because the failure it
prevented was extremely hard to attribute.

**The lesson that outlives the cause:** faulthandler's reentrancy guard means the real access
violation prints a bare `Windows fatal exception: access violation` header with **no thread dump**.
Every stack in such a log belongs to a *preceding* benign exception's dump. Reading one as the
fault is how `mpv.terminate()` and observer registration were each blamed in turn. If a
Windows-only native fault ever returns, loop the **whole suite** rather than one file (one file
crashed 0/20 where full-suite runs crashed ~2 in 6), and run under procdump:

```
procdump -accepteula -ma -e 1 -f C0000005 -n 1 -x <dumpdir> python -m pytest -q ...
```

Use `-e 1 -f C0000005`, never plain `-e`: faulthandler `abort()`s before the fault becomes an
*unhandled* exception, so `-e` alone never fires. Read the dump with `cdb -z <dump> -c '.ecxr; k'`.

### 31. Connect a job's result signals in `configure`, never after `_run_job` returns
`JobManager.start()` calls `thread.start()` before it returns, so `_run_job` hands back a thread
whose worker is **already running**. This is therefore a race, not a wiring order:

```python
thread = window._run_job(worker)
worker.finished.connect(on_finished)  # WRONG: worker may already have finished
```

A worker that completes first emits into nothing, and the connection then waits on a signal that
will never fire again. Nothing raises — the work just silently does nothing. All four callers had
this: a dropped file scanned and discarded (a no-op drop, the defect
`tests/test_worker_lifetime.py` was written to pin, reintroduced by a different route), a session
save that skipped its recent-files entry and left `_save_in_progress` latched so every later save
was blocked, a load stuck on "Loading session…" forever, and an export with no completion dialog.

**Correct form** — `configure` runs after the standard wiring and before the thread starts:

```python
def _wire(thread: QThread) -> None:
    worker.finished.connect(on_ui_thread(on_finished, window))
    worker.error.connect(on_ui_thread(on_error, window))


window._run_job(worker, configure=_wire)
```

(`on_ui_thread` is not decoration — see trap 32 for why a bare closure here runs
on the worker thread.)

Do not call `thread.start()` yourself afterwards; `JobManager` already did, and `JobManager` also
already connects `finished`/`error`/`cancelled` to `thread.quit`.

**Why it hid for so long:** the window is narrow and closes faster on slow machines, so it is
*more* likely on fast hardware and small inputs — one small CSV is scanned in less time than the
main thread needs to reach the next line. It presented as an intermittent CI failure on
ubuntu-24.04 / Python 3.12 only. Reproduced in WSL against that same image: 2 of 12 full-suite
runs failed, 0 of 14 after the fix. Do not chase a job that "sometimes does nothing" through the
worker — check where its signals are connected first.

### 32. A job's completion handler must be a QObject's slot, or be wrapped (D-051)
Connecting a worker's `finished`/`error` to a **closure** gives a *direct* connection. A plain
function is not a `QObject`, so Qt has no receiver whose thread it could queue into and calls it in
the thread that emitted — the worker. Every widget that handler touches is then touched from a
worker thread:

```python
def on_finished(state):
    window._restore_session(state)  # builds rows and panes...


worker.finished.connect(on_finished)  # WRONG: ...on the worker thread
```

It does not raise. Qt refuses the illegal operations one at a time and prints
`QObject: Cannot create children for a parent that is in a different thread`, so the symptom is
warnings in the log, a half-built widget, or an eventual crash — never a traceback at the call site.

**`Qt.QueuedConnection` is not the fix.** With no context object the *sender* supplies the thread
affinity, so the call is merely queued back into the worker thread it was trying to leave.
`tests/test_ui_thread_marshalling.py` pins this, because it is the obvious wrong repair.

**Correct form** — either connect a bound method of a real `QObject` (`window._on_import_finished`,
`thread.quit`), which Qt queues already, or wrap the closure:

```python
from avialsync.ui.job_manager import on_ui_thread

worker.finished.connect(on_ui_thread(on_finished, window))
```

The wrapper is parented to the window and dies with it. `tests/test_ui_thread_marshalling.py`
walks every module under `src/avialsync/` and fails on a worker signal connected to a lambda or a
bare name, so a reintroduction is caught in CI rather than in a warning nobody reads.

**How it was found:** a CI failure on macOS / Python 3.11 whose captured Qt log carried those
cross-thread warnings. They were incidental to that failure — it was a separate race in the test —
but the warnings were real, and four call sites had it: the trigger read, the changes export, and
both session save and session load.

### 33. A `QMenu` reached through `QAction.menu()` dies with the wrapper you drop (test-side)
A helper that looks up a menu and returns its contents hands the caller objects whose owner it has
already released:

```python
def _file_menu_actions(window):
    for bar_act in window.menuBar().actions():
        if bar_act.menu() and bar_act.text() == "File":
            return list(bar_act.menu().actions())  # WRONG
```

The returned list is full of live-looking `QAction`s until the helper's frame goes away, and then
every one of them answers `RuntimeError: Internal C++ object (QAction) already deleted` — because
PySide deleted the real `QMenu` when the last Python wrapper referring to it was collected, and the
actions went with it. Returning the menu alone is not enough either: it is the *owning action's*
wrapper that keeps it alive, so `_file_menu()` in `tests/test_interaction_standard.py` returns
`(bar_act, menu)` and the test holds both.

It reads exactly like a torn-down window, which is the trap: the window is fine. Two unrelated
symptoms in the same module were a genuine one — that fixture built a `MainWindow` without
`qtbot.addWidget`, so pytest-qt never tore it down and the process **segfaulted at interpreter
exit**, on code that predated the tests. Register every window with `qtbot`; it is not decoration.

### 34. Preferences is in the File menu, and `PreferencesRole` is what took it away (D-135)
`QAction.MenuRole.PreferencesRole` moves the item into the macOS *application* menu, which is named
after the running process — "python" for anyone who starts AvialSync from a conda env, where the
user guide, the command palette and the File menu all say File → Preferences…. The action carries
`MenuRole.NoRole` for that reason and keeps `StandardKey.Preferences`. Quit and About keep
`QuitRole` and `AboutRole` (D-022.3): those belong in the application menu whatever it is called,
and `QuitRole` is a notarization requirement. Do not "restore" the role on the Preferences action.
