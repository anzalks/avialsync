# DECISIONS.md — lightweight ADR log
Format per entry: date · decision · context · alternatives rejected · consequences.
Agents: read before coding; append when making irreversible choices; never silently reverse entries.

## 2026-07 · D-051 · MainWindow may not be split into Qt-slot mixins

**Context:** `ui/main_window.py` is ~2 500 lines, over the ~500-line rule
(V-09 / BLUEPRINT P2-maintainability). The obvious cheap fix is to move method
groups into mixin classes that `MainWindow` inherits, keeping every method name
and `self` intact so no caller or test changes.

**Decision:** do not do this. It was implemented, measured, and reverted.

Moving `@Slot`-decorated methods onto a plain mixin class changes how PySide
resolves the connection. Two failures were reproduced, not theorised:

1. `QObject.sender()` returns `None` inside an inherited slot, so every
   `_on_*_thread_finished` handler stopped removing its thread from the job
   registry. Any queue gated on `len(registry)` stalled — a five-camera load
   started three probes and hung.
2. Worse, `worker.opened` reached `_on_video_opened` through a **direct**
   connection instead of a queued one, so `video_grid.add_pane` — which builds
   widgets — ran on the worker thread. `tests/test_ui_main.py::
   test_drop_real_video_completes_async_open` asserts that thread identity and
   caught it. Passing `Qt.ConnectionType.QueuedConnection` explicitly did not
   fix it.

A 2 500-line module is a review hazard. Creating widgets off the UI thread is a
crash. The line-count rule does not outrank architecture rule 3.

**Alternatives rejected:** mixins (this entry); `functools.partial`-bound
connections (same direct-connection problem); relaxing the size rule for this
file (it hides real UI-thread work, which is why the rule exists).

**Consequences:** the split must be done as **composition** — each controller a
real `QObject` that owns its own slots and holds a reference to the window, with
signals connected between two genuine QObjects so thread affinity is preserved.
That is a larger change than a mechanical extraction and needs its own task.
Until then `main_window.py` stays oversized and V-09 stays open. Any future
attempt must keep `test_drop_real_video_completes_async_open` green — it is the
tripwire for off-thread widget creation.

## 2026-07 · D-045 · Bounded reads, source TimeMaps, and scoped channel identity

**Context:** the P3.5 audit left four correctness/scale gaps: `PyramidReader._load_level` leaked to
five subsystems that could each materialise a whole recording; imports accumulated complete channels
with `np.concatenate`; time-series sources had no `TimeMap`, so a sensor on its own clock could not
be aligned; and channel names were treated as globally unique.

**Decision:**
1. `PyramidReader` exposes a bounded read API — `coverage`, `sample_count`, `sample_at`, `value_at`,
   `raw_slice`, `iter_raw_chunks`, `mapped_columns`. `_load_level` is private and an AST guard test
   fails the build if any module outside `core/pyramid.py` calls it.
2. `core/pyramid.ChannelStage` stages parser chunks to disk; `PyramidBuilder.save_levels(
   include_base=False)` lets a streamed import write each raw sample exactly once. `NeoLoader` reads
   blocks lazily and slices per batch.
3. `core/channel_reader.MappedChannelReader` presents a cached channel on the master clock through a
   `TimeMap`. Only bounded results are converted; `mapped_columns` stays in source time on purpose,
   because converting a whole time column would copy the recording. Session schema v6 persists
   sensor `offset`/`drift_ppm`. Re-aligning a source is a redraw, never a re-import.
4. Identity is `ChannelKey(source_id, channel_id)` across plots, readouts, units, visibility, region
   statistics, and export. A bare channel name remains accepted but is logged as ambiguous when more
   than one source owns it.

**Alternatives rejected:** keeping `_load_level` public with a documentation-only warning; an
in-memory chunk list with a size cap (still unbounded per channel); rewriting cached samples to
apply an offset; qualifying every channel label with its filename unconditionally; wide-form export
that assumes all sources share a time axis.

**Consequences:** `core/` gained `channel_reader.py` and must stay headless — `core/session.py` no
longer imports PySide6 and the guard test now imports every core module individually. Cache layout
is unchanged, so existing sidecars stay valid. Pre-v6 sessions load with the identity mapping.

## 2026-07 · D-046 · Session IO and annotation export never run on the UI thread

**Context:** architecture rule 3 was violated by session save, load, autosave, and annotation
export. A session carrying an accepted million-pair frame mapping is not a "fast enough" write, and
on a network drive none of these are.

**Decision:** `engine/session_worker.py` owns `SessionSaveWorker`, `SessionLoadWorker`, and
`AnnotationExportWorker`. Each takes an immutable snapshot at construction, so the UI thread may
keep mutating its own state. Parsing moves to the worker; *applying* a loaded session — creating
panes, starting imports — stays on the UI thread where Qt object ownership belongs. The single
exception is the final autosave in `closeEvent`, which is synchronous by design and documented:
the window is being torn down, so handing that write to a QThread would race widget destruction.

**Alternatives rejected:** a modal progress dialog around a blocking write; `QApplication.
processEvents()` pumping (banned by the production guard); making the close-time autosave
asynchronous and joining the thread in the destructor.

**Consequences:** a Qt heartbeat test gates this — it fails if the event loop stalls more than
500 ms during a one-million-pair session write.

## 2026-07 · D-047 · Presentation is rate-limited; authoritative time is not

**Context:** the 60 Hz tick formatted every readout label and resampled the full pose set even when
those panels were collapsed, and timeline evidence paint scanned every event on every frame.

**Decision:** the master clock, plot cursor, and seek bar still see all 60 ticks per second.
Text-formatting and pose-sampling consumers refresh at 20 Hz and are skipped entirely while hidden.
Discrete events — seek, frame step, pause — pass `force=True` so a stale readout can never be shown
as if it were current. `_update_timeline_views` takes the caller's already-sampled
`time.monotonic()` value and never samples the clock itself, so it cannot perturb drift accounting.
Timeline event lanes keep a sorted time index; paint and hover binary-search it, so their cost
scales with pixels rather than event count.

**Alternatives rejected:** throttling the master clock itself; repainting everything and relying on
Qt's update coalescing; dropping the readout panel from the tick and refreshing it on a separate
timer (it would then disagree with the playhead after a seek).

**Consequences:** 20 Hz is a presentation constant, not a timing guarantee; any test asserting a
readout value must force an update or drive the clock past the interval.

## 2026-07 · D-048 · Video probes run bounded-parallel; native panes stay serialized

**Context:** metadata probing and native pane construction were both serialized, so a four-camera
session paid four probe latencies in a row for work that is independent per file.

**Decision:** up to three ffprobe metadata/timestamp probes run concurrently. Native render pane
construction remains strictly one at a time and in the order the user requested the files, so the
grid layout never depends on which file probed fastest, and D-040's requirement that libmpv accept
commands on one pane before the next is built is preserved. A failed probe is dropped from the
ordering so files queued behind it still open.

**Alternatives rejected:** unbounded probe fan-out (a 32-camera session would thrash one disk);
parallel pane construction; building panes in probe-completion order.

**Consequences:** the probe bound is a constant, not a per-machine calculation; raising it needs a
measurement on spinning-disk and network-mounted media, not just an SSD.

## 2026-07 · D-049 · No splitter pane may be collapsed to nothing

**Context:** the plot area launched with zero height because stretch factors alone let Qt allocate
nothing to a pane whose sibling's size hint already filled the splitter; every splitter also
permitted dragging a child to zero, leaving no handle affordance to recover it.

**Decision:** all four workspace splitters seed explicit proportional sizes before any saved state
loads and set `childrenCollapsible(False)`. Because `QSplitter.saveState` stores that flag, the
policy is re-asserted after `restoreState`, and a restored layout carrying a zero-size visible pane
is repaired to the defaults. The 3D tracking pane is shown only once a source provides complete XYZ
triplets, so it never holds media width or raises the window minimum for sessions without tracking.

**Alternatives rejected:** relying on stretch factors alone; giving each pane a large hard
`setMinimumHeight` (it makes the window unshrinkable); a "reset layout" menu item as the only
recovery path.

**Consequences:** hiding a pane is a deliberate control — the Data Streams collapse button, the
sidebar tab, channel visibility — never an accidental drag. Layout regressions are covered by
`tests/test_ui_layout_resize.py`.

## 2026-07 · D-027 · Timeline Evidence must be named and conditional

**Context:** coverage, sync/TTL events, gaps, and annotations share the master timeline, but an
unlabeled colour-only strip makes scientific evidence ambiguous.

**Decision:** `ui/transport.py` owns the named **Data Streams** presentation with conditional lanes,
inspectable event details, click-to-seek, native splitter handles, a fixed source-label gutter, and
persisted view-only collapse preference. It reads existing UI state; `core/` remains headless and makes
no visual decisions.

**Alternatives rejected:** a permanently visible unlabeled colour strip; a second independent
timeline; presenting sync evidence only in the wizard/sidebar.

**Consequences:** implementation must bucket dense evidence for paint, preserve the ≤2 ms cursor
path, never infer/alter mappings, and have pytest-qt coverage for discoverability and accessibility.

## 2026-07 · D-001 · Master time = float64 seconds, UTC epoch
Context: need one representation across video, 50 kHz data, UI. Alternatives: int ns (rerun-style),
per-source relative time. float64 gives ~µs precision at epoch scale — sufficient (50 kHz = 20 µs
sample spacing); simpler math everywhere. Consequence: never use float32 for time anywhere.

## 2026-07 · D-002 · Video playback = libmpv only — SUPERSEDED by D-075
Alternatives rejected: QtMultimedia (inaccurate seeks), OpenCV (no proper playback pipeline),
GStreamer (dependency pain on Windows/macOS). Consequence: bundle LGPL mpv in installers.
**Superseded 2026-08 by D-075: playback is PyAV.** The rejections above still hold on their own
terms — QtMultimedia and OpenCV are still not frame-exact — but libmpv measured slower than PyAV
at scrubbing (330 ms vs 106 ms, and 338 ms vs 8 ms on a drag) while costing every pip user a
manual OS install. See MIGRATION_PYAV.md.

## 2026-07 · D-003 · License Apache-2.0; no GPL deps — SUPERSEDED by D-069
Enables commercialization and permissive reuse. PyQt (GPL) banned; PySide6 (LGPL) allowed.
**The licence changed to AGPL-3.0-or-later in 2026-08 (D-069).** The dependency rule survives in a
weaker form: LGPL dependencies are still preferred and PyQt is still banned, but the reason is no
longer licence contamination.

## 2026-07 · D-004 · Sidecar cache format
Parsed time series → `<file>.avialcache/` dir: `meta.json`, `t.npy`-style raw mmap arrays per channel,
`pyr_16.bin`/`pyr_256.bin`/`pyr_4096.bin` min/max pairs. Invalidation key: (path, size, mtime, loader
version). Alternatives: HDF5 (heavy dep), Parquet-only (no mmap random access win for pyramids).
**Amended by D-160:** the directory is no longer beside the file; each source has one entry in the
per-user cache folder.

## 2026-07 · D-005 · Chunked ingest is the only ingest path
TimeSeriesSource.read_chunks() iterator; cache builder pulls incrementally. Enables 50 GB files
and streaming later without API break. Full-array loading banned even for small files.

## 2026-07 · D-006 · VideoSource conversion hook is first-class
needs_conversion()/prepare() in the ABC. Image sequences, .cine, split files are plugins, not hacks.

## 2026-07 · D-007 · Frame stepping uses actual frame timestamps
Never 1/fps arithmetic. VFR and dropped-frame footage are normal field conditions.

## 2026-07 · D-008 · Cache key gets content-hash tail
(path, size, mtime, loader_version, xxhash first+last 64 KB). Supersedes D-004 key. Stale-cache
silence is a trust-destroying bug class in a measurement tool.

## 2026-07 · D-009 · Gaps and NaN are rendered honestly
gap_mask at 10× median dt; lines break at gaps; NaN skipped via nanmin/nanmax; sentinel→NaN only
by explicit user config. We never invent data the logger didn't record.

## 2026-07 · D-010 · No-data state is uniform and explicit
Outside a source's bounds: dimmed placeholder (video), empty axis (plot), "—" (readout). Never
freeze the last frame. Timeline = union of source bounds with coverage shading.

## 2026-07 · D-011 · macOS mpv path built first — SUPERSEDED by D-075
Render-API embedding on macOS is the project's highest integration risk; Phase 2 starts there.
**Superseded 2026-08: there is no render-API embedding.** Every platform decodes to a QImage and
blits it, so video rendering carries no per-OS integration risk at all.

## 2026-07 · D-012 · Distribution channels & zero-step guarantee
Release = ONE tag → CI builds ALL channels: (a) OS installers (Inno .exe, .dmg, AppImage) with
LGPL libmpv + ffmpeg BUNDLED — end user does nothing but install & run; (b) PyPI wheel+sdist —
pip users get everything Python-side automatically; libmpv/ffmpeg gap handled by the startup probe
(D-013) plus documented per-OS prerequisites (D-014 superseded). conda-forge recipe as
supplementary channel.
Never ship a release where installers and PyPI are out of version sync.

## 2026-07 · D-028 · Release wheel smoke test gates installers and PyPI

**Context:** a tag release needs one deterministic package-level proof before spending time on
three platform installer builds or publishing to PyPI, while retaining cross-platform correctness
as the first gate.

**Decision:** the tag workflow runs the full cross-platform quality matrix, documentation build,
and distribution build first. It then installs the built wheel into a clean environment and proves
the package imports. Only that successful smoke test unlocks the three installer jobs. OIDC PyPI
upload starts only after every installer passes, and the GitHub Release is created last.

**Alternatives rejected:** TestPyPI as an extra public index and delayed-CI smoke test; a manual
approval gate; publishing to PyPI before every installer has passed.

**Consequences:** a failed installer prevents PyPI publishing and GitHub Release creation. A tag
is therefore complete only when all three installer artifacts and the matching PyPI distribution
have passed their gates.

## 2026-07 · D-029 · AppImage build tool is pinned in the release workflow

**Context:** release access must require no mutable repository variables, matching the hands-off
tag workflow model, but an unverified moving download would violate the release supply-chain gate.

**Decision:** `release.yml` records the fixed AppImageTool release URL and SHA-256 next to the
download-and-verify step. No repository variable or secret is required for AppImage packaging.

**Alternatives rejected:** a mutable `continuous` tool download without checksum verification;
administrator-maintained URL/checksum variables.

**Consequences:** updating AppImageTool is a reviewable source change that updates both values in
one commit. A tag release remains fully hands-off after PyPI Trusted Publishing is configured.

## 2026-07 · D-013 · Lazy mpv import + startup probe — SUPERSEDED by D-075
**Superseded 2026-08: there is no libmpv to probe for.** PyAV ships FFmpeg inside its own wheel, so
the missing-library case this decision defends against cannot occur — pip either installed the
decoder or the install itself failed. The probe, the guided per-OS dialog, and
`ui/diagnostics.libmpv_install_guidance` are removed. What survives in spirit: a missing *runtime*
component must never produce a ctypes traceback at launch, and any message about one must name a
route a pip user can actually take. Original text follows.

`import mpv` is FORBIDDEN at module top level anywhere. video_pane imports lazily after
diagnostics probes for libmpv. Missing lib → app still opens, shows an OS-detected dialog with
the exact install one-liner (apt/dnf/pacman/brew), or on Windows the mpv-dev archive plus
`AVIALSYNC_MEDIA_ROOT`. Every branch must name a route the reader can take without a conda prefix
or the desktop installer, because a pip user has neither. A ctypes traceback at launch is a
release-blocking bug.

## 2026-07 · D-014 · Windows pip auto-fetch of libmpv — SUPERSEDED
Original decision: first run without libmpv on Windows offers a one-click download of the pinned
LGPL libmpv build (URL + SHA256 hardcoded per release) into the app data dir; loaded from there.

**Superseded during Phase 5 by BLUEPRINT.md ("source-checkout native-prerequisite guidance rather
than Windows pip auto-fetch of libmpv").** The app never gained a download path. An application
that fetches and executes a remote binary is a supply-chain surface the project keeps confined to
reviewed CI workflows, which is the same reason `packaging/fetch_media_libs.py` stages only
locally installed media instead of downloading it. Windows pip users therefore install libmpv
themselves and point `AVIALSYNC_MEDIA_ROOT` at it — the route `avialsync.runtime` already
supports, now named by the D-013 dialog and documented in README and `docs/quickstart.md`.

An optional `avialsync[media]` binary companion wheel remains the post-1.0 way to make Windows pip
zero-step. Do not reintroduce an in-app downloader instead.

## 2026-07 · D-015 · LGPL-configured libmpv ONLY in bundles — AMENDED by D-075
libmpv is dual GPL/LGPL; bundling a GPL-configured build would poison D-003. Packaging must use
LGPL builds (-Dgpl=false; e.g. shinchiro LGPL Windows builds) and CI release asserts the build
flavor before bundling. Same for ffmpeg (LGPL configuration, no --enable-gpl).
**Amended 2026-08 by D-075, then retired by D-076.** The libmpv half is void — nothing bundles
libmpv any more. The FFmpeg half is no longer a licence requirement either: with the commercial
dual-licence dropped (D-076), a GPL-configured FFmpeg is simply compatible with
AGPL-3.0-or-later, and the stock PyAV wheels are used as published. LGPL builds remain mildly
preferable for redistribution simplicity, but preferring them is now taste rather than a rule, and
no dependency needs escalating on this ground.

## 2026-07 · D-016 · Code signing: stubbed at v1.0, hooks ready
v1.0 ships unsigned (SmartScreen "Run anyway" / macOS right-click-Open documented in README +
docs). Release workflow contains signing/notarization steps behind secrets-present conditionals
so enabling later = adding secrets, zero code change. Buy Apple $99/yr + Windows signing at
first commercial interest or when Mac-user friction reports appear.

## 2026-07 · D-017 · python-mpv naming — SUPERSEDED by D-075
Dependency is `python-mpv` on PyPI; imported module is `mpv`. The unrelated PyPI package named
`mpv` must never be installed. Pin in pyproject: python-mpv>=1.0.7.
**Superseded 2026-08: the dependency is dropped entirely.** The same naming hazard now applies to
its replacement and is worth carrying forward — the dependency is `av` on PyPI and the import is
`av`. The separate PyPI package named `pyav` is a different distribution; do not mix them.

## 2026-07 · D-018 · Product name = AvialSync (final)
Brand/display: `AvialSync`. Package/module/CLI/entry-point group/paths: `avialsync`
(lowercase, single word). Session ext `.avv`; cache sidecar `<file>.avialcache/`; installers
`AvialSync-Setup.exe` / `AvialSync.dmg` / `AvialSync.AppImage`; env vars `AVIALSYNC_*`;
third-party plugins `avialsync-plugin-<name>`. Casing table is binding (AGENTS.md §Naming).
Agents must not introduce spelling variants or rename anything. ACTION FOR OWNER: register
`avialsync` on PyPI (stub 0.0.1) and the GitHub org/repo before Phase 0 work begins.

## 2026-07 · D-019 · Frame-indexed sources — is_frame_indexed() pre-freeze API addition
`TimeSeriesSource` (core/source.py) gains a non-abstract `is_frame_indexed() → bool` method
defaulting to False.  Loaders whose on-disk format stores raw frame counters (not wall-clock
seconds) override it to return True.  `TrackingLoader` (DLC/LP) is the first such loader.

Resolution order for fps when importing a frame-indexed source:
1. Exactly one video loaded → fps pre-filled from that video; user confirms in one click.
2. Multiple videos loaded → dropdown of video filenames; user picks the matching camera.
3. No videos loaded → manual entry of nominal fps; source recorded as provisional in
   `MainWindow._frame_indexed_sources`.  When the first video is subsequently added,
   `_rebind_frame_indexed_sources(fps)` removes the provisional channels, re-imports with the
   video fps, and clears the provisional list.

fps is NOT added to the cache key (D-008) — re-import always overwrites the sidecar atomically,
which is correct because ImportWorker never short-circuits on a cache hit.

## 2026-07 · D-020 · Inspection layer — what is surfaced where

This entry governs the design of the source-properties, load-provenance, sync-provenance,
precision-readout, delta-measurement, time-display-mode, import-report, and integrity-badge
features (Features A–K in the Phase 4 UX kickoff).

### Single-source-of-truth rule
Every displayed value is read from the object that OWNS it at the time it is needed — never
cached into widget state, never re-probed from disk, never parsed back from a formatted string.
Owners:
  - Video metadata (container, codec, resolution, fps, frame count, GOP, bit-depth): VideoStandardLoader
  - Live video state (measured fps, decode mode): live mpv instance via mpv properties
  - TimeMap (offset, drift, effective source time): VideoPane.time_map
  - Channel metadata (unit, dtype, rate_hz): ChannelInfo returned by loader.channels()
  - Import stats (rows, gaps, NaN, sentinel counts): ImportReport emitted by ImportWorker
  - Integrity flags: IntegrityFlags computed by ImportWorker / VideoStandardLoader at open time
  - Cache state: CacheManager.is_cache_valid() — never duplicated into widget fields

### New headless core module: core/inspection.py
Three frozen dataclasses — no PySide6 imports, test-enforced.
  - ImportReport: rows_parsed, rows_dropped_duplicate, rows_dropped_nonmonotonic,
    gap_count, nan_count, sentinel_count, gap_locations (list[float]), import_timestamp (float)
  - IntegrityFlags: is_vfr (bool), fps_mismatch (bool), has_gaps (bool), drift_nonzero (bool),
    fps_provisional (bool); vfr_threshold_pct = 2.0 % deviation from nominal fps
  - SourceInspection: path (str), loader_id (str), import_config (dict), import_report
    (ImportReport | None), integrity_flags (IntegrityFlags), fps_binding (str — "provisional",
    "bound:<video_path>", or "" for non-frame-indexed sources)

### Session schema bump: v1 → v2
SensorEntry gains: loader_id (str), import_config (dict), import_report (ImportReport as dict).
VideoEntry gains: integrity_flags (IntegrityFlags as dict).
Backward compatibility: v1 sessions loaded with empty reports and zero-flags (never fail).
Version field checked on load; "version": 2 written on save.

### ImportWorker.finished signal change
Old: finished(path: str, cache_dir: str, channels: list[str], bounds: tuple[float, float])
New: finished(path: str, cache_dir: str, channels: list[str], bounds: tuple[float, float],
              inspection: SourceInspection)
ImportWorker computes ImportReport and IntegrityFlags while building the pyramid (gap_mask already
built; NaN/sentinel counts gathered during read_chunks; import_timestamp = time.time() at finish).
All callers (MainWindow._on_import_finished) updated. The fifth parameter is ignored gracefully if
not present (backward compat via **kwargs or signal versioning).

### VideoStandardLoader additions
New probed fields stored as typed attributes after open():
  _container (str), _width (int), _height (int), _pix_fmt (str), _frame_count (int | None),
  _gop_size (int | None), _profile (str).
All probed from the same ffprobe JSON response already fetched — no extra subprocess call.
_gop_size: read from streams[*].codec_tag or inferred from min(pts_dts_diff) in frame_times
  if available; None if indeterminate.
Measured fps: NOT stored in VideoStandardLoader (it's a live runtime property of the mpv
  decoder). Read from VideoPane.mpv.estimated_vf_fps when populating the properties panel.
Decode mode: Read from VideoPane.mpv.hwdec-current when populating the properties panel.

### UI panel strategy: extend, not parallel
VideoInfoWidget in sidebar.py gains a collapsible "Properties" section showing all video fields.
SensorInfoWidget gains a collapsible "Properties" section + "Report…" button.
These are toggle-collapsed by default to keep the sidebar compact.
Module sidebar.py will exceed 500 lines after these additions — it is split into:
  - sidebar.py: SidebarPane (navigation/controls/open buttons) + thin VideoInfoWidget/SensorInfoWidget
    headers (filename, remove button, offset control, visibility checkbox)
  - source_properties.py: VideoPropertiesPanel + SensorPropertiesPanel (the collapsible detail section
    including import provenance, cache status, integrity flags, copy button)
No parallel hierarchy — source_properties panels are children of the existing sidebar widgets.

### Time display modes
TimeDisplayMode enum: RELATIVE (default) | UTC | LOCAL_TOD.
ui/time_format.py: format_time(t_seconds: float, mode: TimeDisplayMode, t_epoch: float) → str
  where t_epoch is the recording start epoch (0.0 if unknown → RELATIVE always from 0).
Stored as a singleton in MainWindow, persisted in QSettings("AvialSync","AvialSync","time_mode").
MainWindow emits time_mode_changed(mode) signal. Transport, VideoPane OSD, ReadoutPanel, and
all properties panels subscribe. format_time() is the ONLY place time is formatted — no inline
HH:MM:SS formatting scattered through widgets.

### Delta measurement: distinct measure points on PlotPane
A/B pins in Transport remain loop-only. Measurement is a distinct two-click mode on PlotPane:
  - PlotPane gains set_measure_a(t) / set_measure_b(t) / clear_measure() public methods.
  - A right-click context menu item "Set measure point A/B" places markers on the plot.
  - When both are set, PlotPane emits measure_changed(t_a, t_b).
  - ReadoutPanel responds to measure_changed, appending a "Δ" section showing:
    Δt, per-channel Δvalue (value_at(t_b) − value_at(t_a)), and per-camera frames-between
    (computed as round((t_b − t_a) * fps) per pane, accessed via player.video_grid.panes).
Rationale: "loop from A to B" and "measure delta A to B" are different user intents. Entangling
them would require mode-switching UX that is harder to discover and test. Separate mechanism is
cleaner and lets both be active simultaneously.

### Import Report access
SensorInfoWidget's "Report…" button opens ImportReportDialog (new file ui/import_report.py):
  a scrollable plain-text view of the ImportReport fields, plus a "Copy as text" button.
ImportReport is stored in SourceInspection which flows into MainWindow._inspections dict
(keyed by path), persisted to session, reloaded on session open.

### Integrity badge
WarningBadge: a small QLabel("⚠", tooltip=<list of anomalies>) on the right side of each
VideoInfoWidget and SensorInfoWidget header. Visible only when IntegrityFlags has any True field.
Clicking opens the relevant Properties section scrolled to the integrity summary.
No new widget class required — populated in the respective header layouts.

### Copy as text
Every collapsible properties section and ImportReportDialog has a QPushButton("Copy as text").
Handler calls QApplication.clipboard().setText(widget.as_plain_text()) where as_plain_text() is
a method returning aligned columns suitable for pasting into a lab notebook or ticket.
No mixin class required — each panel implements the method directly (DRY for 3 call sites
is premature abstraction; AGENTS rule: three similar lines is better than a premature abstraction).

### Gap markers on plot
Gaps (where gap_mask is True) are surfaced as vertical InfiniteLines at gap positions, overlaid
on the existing per-channel coverage_region in PlotPane. No separate timeline strip is built.
Positions loaded from the pyramid gap arrays after import finishes — no re-scan.

### Demo data extensions
generate_demo_data.py extended (NOT make_fixtures.py — fixtures are for CI).
New outputs:
  - examples/data/camera_vfr.mp4: ffmpeg lavfi testsrc with deliberately dropped frames (via
    ffmpeg -vf "select=not(mod(n\,7))" to drop every 7th frame → measured fps ≠ nominal)
  - examples/data/sensors_gaps.csv: 10 kHz signal, 3 gaps at 2s/5s/8s, 500 NaN values,
    200 sentinel (-9999) values
  - examples/data/pose.csv: minimal 2-bodypart DLC file, 300 frames @ nominal 30 fps
  - examples/data/camera_2.mp4: second clean camera with +1.234 s offset in launch_demo.py
  - Non-zero drift (0.5 ppm) set on camera_3 in launch_demo.py
  - Demo load order: camera_1 first (triggers pose.csv D-019 rebind), then camera_2/camera_3

## 2026-07 · D-025 · Plugin API v1 is ingest-only for time series and preparation-aware for video

`TimeSeriesSource` is frozen around capability detection, metadata discovery, and chunked ingest:
`read()` and `time_bounds()` are removed because cache readers own all post-import querying and
source bounds are derived from their persisted data. `config_widget()` is removed: core remains
headless and plugin configuration is JSON-serialisable host-provided data rather than a Qt object.

`VideoSource` retains `needs_conversion()` and `prepare()` (D-006), gains abstract
`time_bounds()`, and is opened through the registry in a worker thread before mpv receives its
prepared media path. Discovery supports Python entry points plus `~/.avialsync/plugins/` drop-ins.
The removed methods must not be reintroduced without a versioned API decision.

## 2026-07 · D-022 · Interaction standard — visible surface, depth in menus, shortcuts as accelerators

### 1. Single authority — one QAction (or one transport signal) per action

Every user-reachable action (button, menu item, context-menu item, keyboard shortcut) MUST
share exactly one implementation path. Parallel handlers are forbidden.

Concretely:
- If an action is in the menu bar, its `QAction` carries the keyboard shortcut (`setShortcut`
  or `setShortcuts`). The matching `QShortcut` in `_setup_shortcuts()` is REMOVED.
- Transport buttons emit a signal; that signal is connected to the engine; keyboard shortcuts
  that duplicate those buttons must emit the SAME signal, not call the engine directly.
- Context-menu items must trigger the SAME `QAction` objects used by the menu bar and toolbars
  (verified by object identity in tests). Never create a second action for the same effect.

Rationale: parallel handlers caused the Ctrl+E / Ctrl+0 double-trigger bug and makes the
shortcuts dialog impossible to keep in sync with reality.

### 2. StandardKey over hardcoded strings wherever a platform standard exists

Use `QKeySequence.StandardKey` for:
- Save session → `StandardKey.Save` (Ctrl+S on Win/Linux, Cmd+S on macOS)
- Open session → `StandardKey.Open` (Ctrl+O / Cmd+O)
- Quit → `StandardKey.Quit` (Ctrl+Q / Cmd+Q)
- HelpContents → `StandardKey.HelpContents` (F1); `?` stays as an alias QShortcut
- FullScreen → `StandardKey.FullScreen` (F11 on Win/Linux; Ctrl+Cmd+F on macOS)

Hardcoded string shortcuts are only acceptable when no StandardKey covers the action
(e.g., `Ctrl+T` for theme cycle, `Ctrl+E` for snapshot, field keys J/K/L).

### 3. macOS menuRoles required

- Quit action: `setMenuRole(QAction.MenuRole.QuitRole)` AND `StandardKey.Quit`
- About action: `setMenuRole(QAction.MenuRole.AboutRole)` — even if just a stub
- Preferences: DEFERRED — no settings dialog exists yet; add when it does

Without `QuitRole`, the macOS app menu has no Quit item, which breaks notarization review
and violates HIG. This was a known omission confirmed at audit (D-022 pre-condition).

### 4. J/K/L shuttle semantics

- **L** — step up through the playback-rate set (0.01×, 0.05×, 0.1×, 0.25×, 0.5×, 1×,
  2×, 4×, 8×, 10×). Each press advances one step; wraps at max. Emits `transport.rate_changed`.
- **K** — pause (equivalent to clicking the pause button; emits `transport.play_toggled(False)`).
- **J** — jump back 1 second (emits `transport.jump_requested(-1.0)`). True reverse-play is not
  implemented; J is a time-jump, not reverse. This is documented in the shortcuts dialog.
- Rationale: J=back/K=stop/L=forward-speed is the industry-standard (Avid, Premiere, DaVinci).
  True reverse requires re-seeking every frame at playback rate which mpv supports but creates
  seek-settle complexity not yet designed. Defer to a future PR.

### 5. A/B button active state

Transport A-in and A-out buttons are `setCheckable(True)`. When a point is set, the button
is shown as checked. When cleared (`_on_ab_clear`), both buttons are unchecked.
Visual differentiation: checked state uses a distinct background to signal "loop is armed."

### 6. Shortcuts dialog rendering

`ShortcutsDialog` must NOT maintain a static string table. Instead:
- `MainWindow._show_shortcuts()` collects all registered `QAction` objects that have shortcuts.
- Passes them to `ShortcutsDialog(actions, parent)`.
- The dialog renders `QKeySequence.toString(QKeySequence.SequenceFormat.NativeText)` for each.
- Grouped by category tag: Playback / Marking / View / File.
- Consequence: it is impossible for the dialog to drift from the actual bindings.

### 7. Open Video → Ctrl+Shift+V, Open Data → Ctrl+Shift+D

The previous bindings Ctrl+V ("Open Video") and Ctrl+D ("Open Data") collide with
system Paste and platform bookmark/dock keys respectively. They are rebound here.

Decision: pre-1.0, zero external users, cheapest moment to change. The new bindings
are less ergonomic but non-colliding.

**TRAP: never bind Ctrl+V or Ctrl+D to any application action.** These are reserved
by the OS/desktop across all three platforms. If a future action needs a shortcut,
use Ctrl+Shift+<letter> or pick a non-colliding combination.
The previous collision was a known bug confirmed at audit; this entry resolves it.

### 8. Accepted numeric/time edits return focus to playback

Space and the playback keys remain protected while a line edit, spin box, or combo is actively
being edited. Once Enter accepts a valid transport time or plot-window limit—or a plot-window unit
is selected—focus moves to the containing non-editor playback surface. The next Space therefore
uses the window-scoped Play/Pause `QAction` instead of remaining trapped in the editor.

### Consequences (what every future agent must not reverse)

- Never create a `QShortcut` for an action that already has a menu `QAction` with
  the same shortcut. The `QAction` is the single authority; the shortcut is set on it.
- Never call `player.set_playing()` or `player.step_frame()` from a keyboard shortcut
  handler. Always emit the corresponding transport signal so the transport bar stays
  in sync.
- Never bind Ctrl+V or Ctrl+D.
- Never leave keyboard focus in an accepted time/window editor; preserve Space while editing and
  return focus to a non-editor playback surface after acceptance.
- Never add a Preferences action without also setting `MenuRole.ApplicationSpecificRole`
  or `PreferencesRole` appropriately.
- J shortcuts dialog rendering must remain derived from live `QAction` registry; no
  static table. If new actions are added, they appear automatically.

## 2026-07 · D-023 · Benchmarks CI-gated; budget-assertion pattern; CI multiplier

### Context
Benchmarks in `tests/benchmarks/` were never CI-gated for two reasons: the file was
named `bench_pyramid.py` (not collected by pytest) and `ci.yml` passed
`--ignore=tests/benchmarks`.  A known regression existed: pyramid build measured 3.3 s
vs the 2 s BLUEPRINT budget.

### Decisions

**Collection:** Renamed `bench_pyramid.py` → `test_bench_pyramid.py` so pytest collects
it normally under the existing `test_*.py` pattern.

**CI step:** Added a separate `Run Benchmarks (budget-gated ★)` step in `ci.yml` that
runs `pytest tests/benchmarks --benchmark-only`.  Kept `--ignore=tests/benchmarks` on
the main test step so regular tests remain fast.  Rationale for separate step (not
inline): budget failures surface as a named, identifiable CI step rather than a
mid-suite failure that is hard to bisect.

**Budget assertion pattern (superseded by D-029):** This initially used one CI multiplier.
Experience showed that a shared hosted runner cannot certify the user-facing timing target at all.
D-029 replaces the multiplier with uncalibrated local timing checks and a GitHub workload-correctness
check. No per-test multiplier is permitted.

**Pyramid build optimization (to meet ≤2s budget):**
Profiling showed two hotspots at 180 M samples (total ~3.3 s):
  1. `np.median(np.diff(t))` — 1000 ms.  Fix: estimate median from every 10 000-th diff
     element (statistically equivalent for uniform/near-uniform sensor data; gap_threshold
     is still correctly set; only changes O(n) → O(n/10000)).
  2. Level-16 vmin/vmax np.save (float64, ~360 MB) — 550 ms.  Fix: cast to float32
     before save (sensor precision is ≤16-bit → float32 is lossless in practice; halves
     IO).  t arrays remain float64 for seek accuracy.

Both changes are backward-compatible: `float()` casts on scalar reads and numpy auto-
promotion on arithmetic work with float32 arrays.  Cache key (D-008) is unaffected —
ImportWorker always rebuilds on open, never short-circuits on pyramid data alone.

**Agents:** Never change the pyramid storage format (dtype, file layout) without bumping
the loader_version in the cache key (D-008) so stale caches are automatically invalidated.

## 2026-07 · D-024 · Pyramid Build Budget Adjustment & Future Format Migration

**Decision:** Increase the Pyramid build budget for 180M samples from 2.0s to 2.5s.

**Rationale:** Profiling demonstrates that the current `.avialcache` sidecar format writes ~3.5 GB of data for a 180M sample track (Level-1 timestamps and values saved as `float64` dominates this volume). Writing 3.5 GB sequentially hits the physical limits of typical PCIe 4.0 NVMe SSDs, bottoming out at an I/O floor of ~2.1 seconds natively before any CPU overhead (decimation math, gap mask computation, etc.) is accounted for. This budget is adjusted *by decision* with profiling evidence attached, not artificially via multiplier.

**Future Optimization (Format Migration deferred post-1.0):**
For uniform-rate sources, the Level-1 `t` array does not need to be written to disk. It is perfectly reconstructible from a `(t0, dt)` tuple, which would save ~1.44 GB of writes per channel and almost certainly bring the build time back comfortably under 2.0s. This optimization requires a cache-format change (bump `loader_version` and refactor format migration) and is explicitly deferred until post-1.0 to prioritize stabilization. The 2.5s budget is therefore considered provisional.

## 2026-07 · D-028 · Hierarchical pyramid construction

**Decision:** Build the 16× display envelope from raw samples, then derive the
256× and 4096× envelopes from the preceding level's min/max values. Compute gap
masks in bounded chunks rather than allocating one full timestamp-difference array.

**Rationale:** Minima and maxima are associative, so hierarchical aggregation is
identical to direct aggregation at each published level, including partial final
blocks. It reduces full-resolution passes from three to one and avoids a large
temporary allocation during gap detection. The 180M-sample build benchmark improved
from 3.11 s to 1.69 s on the development machine while retaining exact envelopes.

## 2026-07 · D-026 · Synchronization is evidence-based, plugin-extensible, and user-accepted

AvialSync is a visual-inspection tool, not an acquisition system or a built-in scientific-analysis
suite. It must align independently-clocked cameras, sensors, electrodes, and tracking data using
TTL/event evidence without changing the raw recordings.

Core will represent raw event timestamps, matched evidence, an affine offset/drift proposal,
residuals, confidence, and accepted provenance. It will support common periodic clocks,
camera-frame triggers, and sparse pulse sequences through deterministic chunked extraction and
matching. Lab-specific file formats and event encodings belong in plugins.

The UI must show the evidence and fit quality, detect ambiguity/outliers, permit manual fallback,
and require explicit user acceptance before updating a `TimeMap`. Accepted provenance is persisted
in `.avv` so an alignment is reproducible and auditable. Sync accuracy and throughput are release
criteria: every implementation requires ground-truth fixtures and benchmarks, and may not regress
existing playback, import, or plotting budgets.

## 2026-07 · D-029 · Separate GitHub workload correctness from local speed certification

### Context

The 180 M-sample pyramid build meets its 2.5 s mark on the defined engineering machine, but it
measured 15.6 s on an Ubuntu GitHub-hosted runner. That runner has shared CPU and ephemeral disk,
so using it as the authority for the raw product mark produces false failures. Scientists care
about app responsiveness under a real multi-camera, multi-stream session, not CI build speed.

### Decision

GitHub Actions verifies the representative three-camera, four-stream workload for correctness only.
The local `pytest --benchmark-only` command enforces the raw 2.5 s / 5 ms / 2 ms / 250 ms timing
marks, without any multiplier. The cross-platform matrix never claims shared hosted hardware can
certify user-facing speed. Per-test multipliers remain prohibited.

## 2026-07 · D-030 · Test-level watchdog for cross-platform Qt verification

### Context

Two Windows test jobs remained inside pytest for more than fifteen hours, despite the workflow's
job timeout. A job-level timeout only tells us a runner is wedged; it does not identify the test or
provide the stack needed to fix a Qt, worker, or subprocess deadlock.

### Decision

The development-only `pytest-timeout` dependency (MIT) runs every CI test with a 60-second,
thread-based watchdog. It reports the exact stuck test and its Python stack, then fails the job.
The timeout applies to correctness tests only; local performance benchmarks retain their own timing
marks and are not weakened. Raising a workflow timeout or skipping a timed-out test is forbidden.

**Platform correction:** Qt documents its `offscreen` platform plugin as fully supported only on
X11. Windows CI therefore overrides the global headless setting with the native `qwindows` backend
for its QWidget tests. Linux and macOS continue to use offscreen testing. This is a test-platform
selection fix, not an application behavior change.

## 2026-07 · D-031 · Libmpv commands stay on the Qt-owning thread — SUPERSEDED by D-075
**Superseded 2026-08: there is no libmpv client to hold a thread affinity.** A pane hands its
decode thread a wanted time and the thread answers with a frame; there is no property observer to
get stuck. The general rule that survives is narrower: widgets are only touched on the UI thread,
which Qt enforces anyway. Original text follows.


### Context

The macOS Python 3.12 CI job could load libmpv but intermittently left the observed `seeking`
property true after an exact seek. The command had been sent from a `QThreadPool` worker while the
embedded video pane and its property observers belonged to the Qt UI thread.

### Decision

`SeekGroup` fans out `mpv.seek` calls from the Qt-owning thread. The call only queues an operation
in libmpv; decode and property observation remain on libmpv's own threads. Settling continues to
require the observed `seeking=False` state and target `time-pos`, never a sleep. This preserves a
responsive UI without cross-thread access to an embedded libmpv client.

## 2026-07 · D-032 · Headless CI uses null video, decoded-frame evidence, and explicit mpv ownership — AMENDED by D-075
**Amended 2026-08.** The `vo=null` half is void: there is no headless special case, because the one
rendering path is the same everywhere. The other two halves **still govern and are stronger now** —
frame accuracy is proven by decoding a frame-index strip out of the pixels the pane painted, and a
pane's decode thread is stopped explicitly rather than left to QWidget destruction. Original text
follows.


### Context

The D-030 Windows `qwindows` correction still required a hosted runner to behave like a desktop
compositor and led to failures inside native embedding. Separately, a successful exact-seek command
or a rendered screenshot could represent an old frame, and leaving pane shutdown to QWidget
destruction left libmpv event threads alive during test teardown.

### Decision

This supersedes only D-030's platform correction. GitHub Actions uses global
`QT_QPA_PLATFORM=offscreen` on all OSes. `VideoPane` detects that boundary and selects libmpv
`vo=null`; production native Windows/Linux embedding and the macOS render-API path are unchanged.
Windows CI provisions a pinned libmpv archive, verifies its SHA-256, and runs `import mpv` before
the suite.

Exact-frame golden tests use `screenshot-raw video` and decode the frame-strip fixture. An
unavailable or stale pre-seek raw snapshot is rejected and retried through the Qt event loop at a
bounded interval; they never sleep, skip, or accept a stale displayed frame. They require delivered
`seeking`/`time-pos` target evidence and, if a Windows observer is delayed, repeat the same exact
seek once before failing. Runtime seek coordination continues to use delivered observer values and
target properties; callbacks must not re-enter libmpv.

Shutdown is owned by the widget hierarchy: `MainWindow.closeEvent()` first calls `Player.stop()` to
remove its precise tick timer, then `VideoGrid.shutdown()`, which closes each `VideoPane` and
terminates libmpv before Qt destroys the widgets. Decode and property handling remain libmpv-owned
during playback; explicit ownership makes teardown deterministic.

### Consequences

CI certifies cross-platform timeline/decode correctness and catches lifecycle faults without
claiming a hosted runner certifies native compositing or performance. D-029 remains the authority
for local timing marks.

### macOS render-client teardown amendment

For the native macOS render API, the libmpv OpenGL render context is explicitly freed while its
`QOpenGLWidget` is current, before `mpv.terminate()` destroys the client. The opposite order leaves
the Qt render object holding an invalid mpv client and aborts the process on exit. This is a lifecycle
ordering rule only; it does not alter seek, decode, or rendering behavior while the app is open.

## 2026-07 · D-035 · Exact seeks decode without frame dropping

**Context:** libmpv permits decoder frame dropping during high-resolution seeks by default. Its
reported target time can therefore advance before the raw decoded frame has replaced the prior
frame, producing stale-frame evidence in cross-platform golden tests.

**Decision:** every `VideoPane` configures `hr-seek-framedrop=no`. Paused exact seeks decode through
the requested frame before the raw-frame golden assertion is made. Playback retains its normal
frame-dropping behavior, so synchronization correctness during playback is unaffected.

**Alternatives rejected:** accepting a stale screenshot; a fixed sleep; a test-only mpv setting
that would leave the shipped paused-seek path unverified.

**Consequences:** exact paused seeks can take longer on long-GOP media, by design. This is the
explicit fidelity side of the application's speed-and-timing release criteria.

## 2026-07 · D-033 · Packaging inputs are explicit and CI artifact builds are a separate gate

### Context

PyInstaller sets `SPECPATH` to the directory containing a spec. Treating it as the repository root
breaks source discovery. Converting an unset `AVIALSYNC_MEDIA_ROOT` directly to `Path` also maps it
to the current working directory, allowing unrelated files to enter an artifact.

### Decision

The spec derives the project root from `Path(SPECPATH).parent`. It stages media only when
`AVIALSYNC_MEDIA_ROOT` is non-empty and is a directory; an invalid supplied path is a hard error.
Pull-request CI builds a media-free PyInstaller artifact on every OS. The tag-only release workflow
is responsible for providing and licence-verifying the explicit media inputs.

### Consequences

Build failures identify a path or declared-input defect early without making CI artifacts equivalent
to release installers. Keep the spec force-added despite the repository-wide `*.spec` ignore rule.

## 2026-07 · D-034 · Themes are palette/font appearance, never interaction redesign

### Context

The original theme stylesheet styled slider grooves/handles, splitters, scrollbars, and other
standard controls. Qt application stylesheets replace parts of the native style engine, so selecting
Dark or Light could change the seek bar's geometry and other interaction affordances. For scientific
inspection, a colour preference must not change how the shared timeline or plot navigation behaves.

### Decision

`ui/theme.py` changes only `QPalette` roles and the explicit application-font preference. It retains
the native Qt widget style and applies no application-level QSS. Palette-aware custom views read
their colours from the current palette. A theme change must preserve seek-slider geometry, range,
value, and exact-seek semantics; plot range/follow state; playback; shortcuts; splitter and scrollbar
behavior; and window/view layout. Accessibility font scaling may reflow text, but it cannot change
those behaviors or stored view state.

### Consequences

Tests switch through System, Dark, and Light while asserting seek and plot state remains intact.
Future visual refinements use palette roles or local, non-interaction decoration; they must not
reintroduce global control selectors.

## 2026-07 · D-036 · PR and tag quality use one cross-platform test contract

### Context

The tag workflow is the release authority, but it had gradually diverged from pull-request CI:
fixture generation relied on runner defaults, its test command omitted the per-test Qt watchdog,
and Windows installer staging sourced mpv from a different, unverified package path. Those gaps
can make a green PR fail late on a tag or let a release test a different media boundary.

### Decision

Both quality matrices run Ubuntu, macOS, and Windows on Python 3.11 and 3.12 with global Qt
offscreen mode; explicit ffmpeg/libmpv dependencies; deterministic fixture regeneration; and the
same 60-second `pytest-timeout` command. They use checkout v5 and setup-python v6 on GitHub-hosted
runners. Windows quality and installer staging use the same checksum-verified libmpv archive and
an import probe; ffmpeg remains sourced from Chocolatey.

The platform installation commands remain local to each OS rather than being hidden behind a
generic action, because their package layout and DLL discovery semantics differ. A Python
regression test asserts the shared contract in both workflow files.

### Consequences

A change to the quality gate that affects PR and release behavior must update both workflows and
the parity assertion in the same review. A tag failure is now evidence of an OS-specific packaging
or release-only operation, not a silently weaker test invocation.

## 2026-07 · D-037 · Releases require a tag reachable from main

### Context

Git tags are repository-wide references, not branch-owned objects. A `v*` tag can otherwise point
to an unreviewed side-branch or detached commit while still matching the release trigger.

### Decision

The tag workflow first fetches `origin/main` and proves the tagged commit is its ancestor with
`git merge-base --is-ancestor`. Release quality and documentation jobs depend on this gate, so no
distribution, installer, PyPI upload, or GitHub Release can run from a non-main tag.

### Consequences

Create release tags only after the intended release commit is pushed to `main`. The local
`prepare_release.py` helper enforces the same branch requirement before it creates a tag.

### Ubuntu AppImageTool amendment

The pinned AppImageTool release uses the FUSE 2 ABI. GitHub's Ubuntu 24.04 image provides that
ABI through `libfuse2t64`, which must be installed in the Linux installer job before executing the
tool. Do not install the obsolete `fuse` package; it is not needed for this headless build.

The AppDir must also stage the reviewed `avialsync.png` icon declared by `avialsync.desktop`.
`assets/icons/avialsync-source.png` is the canonical artwork; `tools/generate_icons.py` produces
the Linux PNG, Windows ICO, macOS ICNS, and runtime PNG from it. AppImageTool treats a missing
declared icon as an artifact-integrity error, so the packaging test asserts both the declaration
and staged source asset. The AppDir also provides the required `.DirIcon` symlink and validates
its desktop file with `desktop-file-validate` before AppImageTool runs.

## 2026-07 · D-038 · Windows video panes use libmpv's Qt OpenGL render API — SUPERSEDED by D-075
**Superseded 2026-08: neither render path exists.** The grey-surface failure this decision worked
around was a property of libmpv's native `wid` child window; painting a decoded QImage has no such
failure mode. The overlay-transparency requirement it also records still stands. Original text
follows.


### Context

On affected Windows compositor/driver combinations, libmpv's native `wid` child window decodes
media and reports advancing timestamps but presents a uniform gray surface inside Qt. The tracking
overlay must be visually transparent so it never covers an otherwise working video surface.

### Decision

Interactive Windows and macOS panes use the libmpv OpenGL render API through `QOpenGLWidget`.
Headless Windows continues to use `vo=null`. The Win32 `wid` value remains safely cast to an
unsigned 32-bit HWND for any future native embedding fallback, but it is not the default renderer.
`PaintCanvas` uses transparent/no-system-background attributes and does not autofill its background.

### Consequences

Windows video rendering shares the explicit render-context lifecycle already required on macOS.
Any renderer change must verify visible decoded frames in an interactive window, not only mpv
timestamps or `screenshot-raw` evidence. The gray-surface failure and overlay opacity are covered
by the pane configuration and timing tests.

## 2026-07 · D-039 · Release bundles own the complete media runtime — AMENDED by D-075
**Amended 2026-08: playback needs nothing bundled**, since PyAV carries FFmpeg into every channel.
What bundles still own is the FFmpeg *command line* for proxy generation, clip export, and the demo;
staging validates `ffmpeg` and `ffprobe` and no longer looks for a video library. Original text
follows.


### Context

An end user must not configure Conda, `PATH`, FFmpeg, or libmpv after installing AvialSync. Source
checkouts still use locally supplied native tools, but a release bundle must include both playback
and metadata-probing executables plus the dynamic libraries they require.

### Decision

Release staging rejects a media directory that lacks `ffmpeg`, `ffprobe`, or libmpv. On Windows and
macOS it copies the dynamic libraries from the dedicated media-package roots; Windows keeps the
libmpv dependency DLLs together with `libmpv-2.dll`. At startup, `avialsync.runtime` gives bundled
media precedence and configures it before the lazy `mpv` import. Video inspection resolves an
explicit `ffprobe` executable rather than relying on the process working directory.

### Consequences

`AvialSync-Setup.exe` is the supported plug-and-play route. A source checkout documents its two
unavoidable native prerequisites separately. Any future packaging change must retain the staging
validation and a clean-environment installer smoke test.

## 2026-07 · D-040 · Sidecar writes use bounded concurrency and failures remain observable

### Context

The 180-million-sample pyramid retained exact values and the settled sidecar format, but a Windows
audit measured a repeatable 3.25-second build against the 2.5-second engineering mark. Profiling
showed that independent NumPy sidecar writes dominated the path. The same audit found broad
exception handlers that could turn diagnostic, autosave, seek, or shutdown failures into blank UI
state without evidence.
The Windows demo also started four metadata workers and then constructed four libmpv/OpenGL panes
in one burst. It could freeze before any pane appeared. Its initial exact seeks raced libmpv file
loading, and a fast tiny file could emit readiness before the queue handler was connected, leaving
the remaining videos permanently queued.


### Decision

`PyramidBuilder` reduces every published level deterministically, then persists independent arrays
through one bounded three-worker pool. Every future is joined and its exception propagated before
the builder returns. The file layout, dtypes, gap semantics, and cache loader version do not change.
All-NaN envelope blocks remain valid but no longer emit `RuntimeWarning`.
Video metadata probes and native pane initialization are serialized. A pane retains seeks until
libmpv emits `file-loaded`; queue advancement is connected before playback begins and occurs only
after that readiness signal. Failed probes advance when their worker exits. Decode and rendering
remain libmpv-threaded after initialization.


Production-code architecture tests reject `QApplication.processEvents()`, `shell=True`, and
`except Exception: pass`. Expected transient failures may be handled at adapter/UI boundaries, but
they must be narrowed, logged, returned in diagnostics, or surfaced through an actionable signal.
Disk diagnostics use unique temporary files and always clean them up.

### Consequences

The five-round Windows build mean measured 2.07 seconds with the unchanged 2.5-second assertion.
The worker count remains a small constant; do not scale it with channel count or CPU count. The
native Windows release-demo probe completed with four ready video panes, 12 data channels,
empty video/data queues, and 175 event-loop ticks during its bounded 20-second run.

CI bundles must start and exit cleanly. Staged-media release bundles receive a fresh isolated demo
directory and must generate and load four videos and all 12 channels within 120 seconds.

Native window compositing still requires installer smoke tests on physical Windows, macOS, and Linux;
hosted offscreen CI certifies decode/timeline/lifecycle correctness, not desktop-driver behavior.

## 2026-07 - D-041 - 3D tracking is a cache-backed current-pose view

The 3D view consumes complete `name_x` / `name_y` / `name_z` channel triplets from the same
`PyramidReader` objects used by plots and readouts. It is not a new source type, does not alter the
frozen plugin API, and receives time only from `Player`'s `MasterClock` update path.

`VideoGrid` and `Tracking3DPane` share a native horizontal `QSplitter`, producing a draggable
vertical handle whose local geometry is stored in QSettings. The view samples one nearest cached
pose, groups shared timestamps per source, and custom-paints only that pose; it never loads or draws
a full trajectory on a clock tick. The 128-point cursor benchmark retains the 2 ms budget.

No skeleton edges are inferred from point names because doing so would invent scientific semantics.
Explicit topology can be added later through versioned plugin/configuration metadata. PyOpenGL and
GPU-specific scene libraries were rejected here: the bounded QPainter projection is portable,
adds no dependency, follows the active palette, and is substantially below the cursor budget.

## 2026-07 · D-041 · TimeMap exact piecewise interpolation

**Context:** The application previously strictly enforced a single affine (`offset` + `drift_ppm`) mapping for all sources. While mathematically sound for slightly-drifting clocks, this cannot correctly map dropped frames (gaps) from a Variable Frame Rate (VFR) container back to a continuous hardware trigger sequence (e.g. CSV frame timestamps). An affine mapping causes progressive visual drift during playback and seeking when frames are dropped.

**Decision:** `TimeMap` accepts an optional `_exact_master` and `_exact_source` interpolation array pair. When present, `to_source` and `to_master` evaluate the exact timestamp mapping via `numpy.interp`, entirely overriding the affine fallback.

**Alternatives rejected:** Passing a custom TimeMap subclass (violates static type expectations and UI decoupling); rewriting the media container's timestamps on disk using ffmpeg (modifies user data, slow); generating a temporary mpv `--tcfile` (causes OSD and internal app state to misalign with true frame timestamps).

**Consequences:** `SyncWizard` provides an "Exact Index (1:1 Frame Mapping)" mode. If chosen, `SyncWorker` maps the reference index to the video index (with a user-supplied offset) 1-to-1. Video playback natively pauses on missing frames exactly when the CSV indicates a gap, preserving 0 drift across the entire timeline regardless of container defects. Session schema v5 persists both complete timestamp arrays; loading a session restores the exact mapping rather than degrading it to the affine summary.

## 2026-07 · D-042 · Plots use one fixed, shared oscilloscope sweep

### Context

Continuously translating every plot range makes the X-axis labels move during playback and the
discrete window selector cannot express the inspection interval a user actually needs. Giving each
row its own navigation control would also allow channels to show different time spans and undermine
visual comparison.

### Decision

Every time-series row shares one fixed `0…window` X range. The master-clock time deterministically
selects a sweep anchored at the master timeline start: the trace is revealed from left to right,
then the next bounded pyramid slice starts at the left edge. A numeric window limit and
`ms` / `s` / `min` / `h` unit selector define the scale for one linearly mapped, fine-grained
slider below the complete plot stack. Plot rows do not pan or zoom independently. Their small close
buttons route through the existing sidebar checkbox and do not create a second visibility state.

Ordinary clock ticks update only the playhead and a paint clip over pre-decimated curve data.
Pyramid queries occur when a sweep boundary is crossed, when the shared duration changes, or when
sources change. Absolute master timestamps remain authoritative for annotations, gaps, coverage,
and measurement points; they are converted to sweep-relative display positions only at render time.
Slider drags expose the pending value immediately but cap pyramid refreshes to the display cadence;
release always commits the newest value. Resize storms similarly issue one deferred refresh at a
quantized final viewport width, and hidden rows are skipped.

### Consequences

All plots retain one X-link, one duration, and one navigation control. The explicit limit makes
millisecond inspection and hour-scale coarse adjustment predictable without a second scrollbar.
Session `plot_x0`/`plot_x1` compatibility fields persist `0` and the shared duration without a
schema bump. The cursor benchmark uses populated plot rows and retains the 2 ms release budget;
a four-channel committed-window refresh must remain below the 30 ms UI-worker threshold.

## 2026-07 · D-043 · Presentation timestamps own video timing and exact interaction

### Context

Containers can declare a constant nominal rate while their presentation timestamps are variable.
Repeatedly extracting every packet timestamp also makes long-video reloads unnecessarily slow.
After a user accepts a 1:1 frame-trigger mapping, arbitrary exact scrub times and fixed-delay
frame-step callbacks can leave the master cursor between the evidence timestamps.

### Decision

`VideoMetadata` is an additive, defaulted `VideoSource` v1 extension. Standard video classifies
CFR/VFR and computes measured/range rates from presentation timestamps; the container's rate remains
visible only as nominal evidence. The timestamp array is stored in the normal content-hash-validated
sidecar and mmap-read on later opens. The OSD and properties panel consume this format-neutral
metadata and show timing classification, both nominal and measured evidence, codec, and byte size.

For an accepted exact mapping, the first active exact-mapped pane is the reference frame clock.
Exact scrub release, pause, and stepping snap the master clock to its nearest/adjacent accepted
trigger timestamp, then all panes receive their own `TimeMap` target. Playback uses the local
piecewise mapping slope and half-frame drift tolerance. libmpv commands remain on the Qt-owning
thread and exact settling still requires delivered seek-state and target-time evidence.

Active playback never blocks `MasterClock` on a pane's `seeking` observer. An unsettled pane drops
frames and rejoins independently; healthy panes and non-video views continue. libmpv render and OSD
callbacks use a latest-value pending slot rather than enqueueing one Qt invocation per callback.
Unchecked video panes remain loaded but paused and absent from seek/drift fanout, and their stored
visibility survives every grid or fullscreen relayout.

### Alternatives rejected

Trusting `r_frame_rate`; showing only one average VFR number; decoding frame metadata on every open;
`time × fps` frame indices; a 50 ms frame-step timer; issuing one exact seek per playback frame.

### Consequences

Existing third-party video plugins remain source-compatible because `video_metadata()` has a
default implementation. Timestamp-aware plugins can override it. Cached timestamp format changes
must bump its loader version. The four-video application-side exact-mapping dispatch benchmark must
remain below 2 ms, as must a four-video 120-frame callback burst after coalescing; real decode still
owns the existing 250 ms three-camera exact-seek budget.

## 2026-07 · D-044 · Plot presentation separates review, sweep, and scope

### Context

D-042 correctly established one fixed shared plot duration, stable X coordinates, bounded pyramid
queries, and close-to-checkbox visibility. Its clear-and-restart reveal is useful oscilloscope
behaviour but is not sufficient for two different field tasks: inspecting a complete recorded page
while paused and monitoring playback with an ECG-like overwrite sweep. Repeated X axes, automatic
Y movement, equal-weight min/max lines, arbitrary rainbow traces, competing overlays, and two
similar-looking sliders also obscure scientific comparison without adding information.

### Decision

D-042 remains authoritative for shared time state and performance: all plots keep one X link, one
duration, one global horizontal navigator, absolute-time overlays, pyramid-only data, boundary
queries, and the existing visibility route. Its clear/restart display remains available as
**Scope** style.

Presentation gains three explicit states defined by `PLOT_UX_PLAN.md`: paused/scrubbed **Review**
shows the complete fixed page; live **Sweep** retains the previous page until a bounded eraser gap
overwrites it; live **Scope** retains the current clear/restart behaviour. Sweep is the default
fresh live-style preference, while Scope remains selectable. Strip/Roll, which translates X labels,
is not part of this refinement.

Data Streams is extended into the only full-session horizontal navigator by adding a draggable
visible-window rectangle without removing its coverage, Sync/TTL, gap, annotation, detail,
collapse, splitter-resize, or click-to-seek responsibilities. Its width follows the shared duration
and is not a second duration state. Time-span entry retains a number,
`ms` / `s` / `min` / `h` selector, and continuous slider; unit changes convert rather than
reinterpret duration, and the slider mapping is logarithmic or piecewise-monotonic. Individual
rows may have Y Fit/Auto/Manual state and one shared vertical channel-list scrollbar, but never
independent X navigation.

The visual hierarchy uses one bottom master-time axis, fixed channel gutters with unit/range and
close-to-hide, a single min/max envelope, semantic palette roles, quieter grids, and pooled/shared
overlays where possible. Controls may move to plot, video, annotation, or transport groups, but
existing QActions/signals, shortcuts, and capabilities remain the single authorities and cannot be
deleted. Widgets retain normal Tab focus; shortcut arbitration, not blanket `NoFocus`, protects
Space during text editing.

### Alternatives rejected

Replacing D-042 with an always-scrolling strip chart; giving each row its own scrollbar or time
range; removing the current Scope behaviour; midpoint-only decimation; continuous hidden
auto-ranging; a global QSS restyle; deleting controls because their layout changes; implementing
the refinement as one uncharacterized rewrite.

### Consequences

The work proceeds in the tested slices in `PLOT_UX_PLAN.md` §13. Existing `.avv` files remain
loadable and new presentation fields are optional with explicit defaults. Ordinary clock ticks
still cannot query the pyramid or scan all evidence, retained sweep buffers are bounded to the
current/previous page, and the populated ≤2 ms cursor, ≤16 ms plot, and 30 ms UI-callback ceilings
remain release gates. `HANDOUT.md` must distinguish planned from implemented slices.

---

## 2026-07 · D-045 · The AOL encoder axis is seconds-since-midnight, unwrapped

### Context

AOL sessions place video, 3D EKS tracking, and the encoder log on one master timeline. The manifest
reads each camera's absolute UTC start epoch, and `drop_worker._collect_aol_candidates` subtracts the
session's anchor-date epoch from it. `AOLEncoderLoader._parse_wall_clock` independently produces
seconds since midnight from the log's `HH:MM:SS:mmm` column.

An audit claimed the encoder was therefore misaligned because it ignores `config["anchor_date"]`.
Measuring the reference session (`2026-05-08/experiment_1/09-35-24`) disproved this: video covers
master `[34526.312 … 34586.502]`, EKS `[34526.312 … 34586.499]`, encoder `[34526.082 … 34586.964]`.
All three already share one axis, and the encoder correctly brackets the cameras by ~0.2–0.5 s.

### Decision

Seconds-since-midnight (UTC) is the AOL master axis. `AOLEncoderLoader` must NOT add the anchor
epoch; `config["anchor_date"]` is accepted for provenance and deliberately unused. Across midnight
the encoder axis is *unwrapped* (86400, 86401, …) rather than wrapped to 0, because video and EKS
master time is epoch-derived and keeps increasing.

### Alternatives rejected

Adding the anchor epoch inside the encoder loader (shifts it ~20.6 days out of alignment on the
reference session); moving video/EKS to absolute epoch instead (a larger change that alters every
existing AOL `.avv`); wrapping the encoder at midnight (desynchronises by a full day).

### Consequences

`test_encoder_axis_is_seconds_since_midnight` pins the axis and names this entry, so the withdrawn
"fix" cannot be reattempted silently. Any future move to absolute epoch must change the manifest,
the loader, and the session schema together.

---

## 2026-07 · D-046 · Pose data drives the overlay and 3D view, never plot rows

### Context

An AOL session emits 27 3D EKS channels plus, per camera, an EKS-fused 2D prediction and one file
per contributing model (~81 2D channels per camera on the reference session, 12 files across three
cameras). Previously only the 3D file was discovered, everything imported became plot rows, and the
overlay was fed from `plot_pane.sources_changed` — so every pane received every camera's points, and
3D millimetre coordinates were painted as if they were pixels.

Channel names are not unique across these files: every camera and every model emits `head_bar_x`.

### Decision

Import candidates carry a `role`: `"overlay2d"`, `"pose3d"`, or absent for ordinary recorded
signals. `MainWindow._on_import_finished` routes by role — pose sources register with the overlay or
the 3D view and are **not** plotted; only signals like the encoder get plot rows. 2D tracks are
routed to the pane for their own video path, never broadcast. Overlay readers are built from each
source's own sidecar cache, so duplicate channel names across cameras and models cannot collide
without waiting for the global `(source_id, channel_id)` identity work.

2D overlays carry no `start_epoch`: they are painted against mpv's media clock, which starts at 0.
3D pose keeps `start_epoch` because the 3D view works in master time.

The 3D view's vertical axis is detected from head/foot landmark names and flipped so head renders
above toes; data with no recognisable landmarks keeps a neutral Z-up default rather than guessing,
and an explicit user choice pins the orientation against later loads.

### Alternatives rejected

Plotting pose channels and hiding them afterwards (still builds ~250 plot rows); inferring the
overlay target by matching channel names at paint time (relies on the very uniqueness that does not
hold); a fixed Z-up 3D projection (renders the reference session edge-on); inferring skeleton
topology from names (already rejected by D-041).

### Consequences

`tests/test_aol_pose_routing.py` covers per-camera targeting, the plot-row exclusion, ensemble vs
model colouring, and the empty-camera-token fallback. The overlay legend names each source, so
colour is never the sole distinction. The frozen v1 plugin contract is unchanged: `role` is host
supplied import configuration, not a new loader API.


## 2026-07 · D-052 · Encoder log aligns to relative zero on manual import

**Context:** D-045 and the original architecture dictated that the encoder log remain
in seconds-since-midnight, keeping it on the same axis as EKS tracking and the
AOL video streams (which are shifted via manifest offset by `drop_worker`). However,
when imported manually outside of an AOL session, videos and CSVs natively start at
0.0, leaving a ~9 hour gap between them and the encoder.

**Decision:** The encoder loader now checks if it's being invoked manually -- the
absence of `auto_resolved` in the configuration, which `drop_worker` sets to `True`
on every candidate it builds for an AOL session. `anchor_date` is not a valid signal
for this: a normal auto-detected session with a resolved anchor date carries
`anchor_date` too, so keying off its presence would misclassify real sessions as
manual imports. When manual, the loader subtracts its first timestamp to become
"time only" (relative, starting at 0.0), perfectly aligning it with manual video
and tracking streams. AOL session loads remain unaffected and preserve the strict
seconds-since-midnight axis needed for multi-camera correlation.

## 2026-07 · D-053 · Drift is judged against the frame interval, and per-frame UI work is capped

**Context:** playback juddered on Windows and on fast machines with 4+ cameras, described as a
"seek and show" behaviour. Two independent costs scaled with `panes × decoded fps` on the UI
thread.

First, the drift corrector. libmpv's `time-pos` is the timestamp of the frame *on screen*, so it
only advances when a frame is presented. Sampled by the 60 Hz tick against a continuous master
clock, a decoder keeping perfect time still reads back as 0–1 whole frame intervals behind. The
corrector compared `|time_pos - source_t|` against a *half*-frame tolerance — a deadband narrower
than the observable's own quantum, which no healthy pane can satisfy. Driving the real
`Player._on_tick` with a decoder pinned exactly to master measured **48 `mpv.speed` writes per
second per pane**. Each write takes libmpv's core lock away from the decoder threads.

Second, presentation. `_observe_time` fires once per presented frame per pane and relaid out the
OSD label and composited the tracking overlay every time — 720 UI-thread repaints/sec at six
cameras and 120 fps. `PaintCanvas._video_scale` additionally read `mpv.dwidth`/`dheight` from
inside `paintEvent`, taking libmpv's core lock on the UI thread during a paint (measured 26–34 µs
typical, 165 µs p99, per pane per frame).

**Decision:**

1. Drift is measured as `residual = (time_pos - source_t) + interval/2`, centring the expectation
   inside the frame-display window, with a deadband of one full interval
   (`_SOFT_CORRECTION_FRAMES`). `VideoTimingMixin.frame_interval_at_master()` replaces
   `sync_tolerance_at_master()` so the units are unambiguous at the call site.
2. The residual is smoothed per pane (`_DRIFT_SMOOTHING`) because the raw value is frame-quantised,
   and the commanded speed is quantised (`_CORRECTION_STEP`) and written only on a change of step.
3. The 5-tick hysteresis now guards the soft speed nudge as well as the hard re-seek.
4. A corrective seek drops that pane's `_drift_estimates` entry: the estimate describes where the
   pane *was*, and keeping it holds the pane above threshold and re-seeks it in a loop.
5. OSD text and overlay repaints are rate-limited to `_OSD_MAX_HZ` (20 Hz, matching
   `player._PRESENTATION_HZ`), leading-edge with a trailing single-shot timer. `PaintCanvas`
   skips the repaint entirely when it has no readers or tracks.
6. `paintEvent` never reads an mpv property. A `video-out-params` observer mirrors the displayed
   size into `VideoPane.video_size`.
7. Every pane sets `audio="no"`. The application exposes no audio feature anywhere, yet each pane
   was opening an audio output and letting mpv's default `video-sync=audio` slave video timing to
   it. Measured to roughly halve the cost of the property calls above.

**Alternatives rejected:** removing the corrector entirely (real drift on a struggling decoder
would go uncorrected); tightening the gate on `mpv.speed` writes without fixing the deadband
(treats the symptom, and the underlying oscillation still commands a modulated rate); moving OSD
updates onto the existing `Player` presentation tick (a paused seek or frame step must paint
immediately, which a fixed tick cannot guarantee); flipping `hr-seek-framedrop` back to mpv's
default — that is D-035's settled fidelity trade and it affects paused exact seeks, not playback.

**Consequences:** a healthy pane now provokes zero speed writes and zero re-seeks; a decoder
running 3 % slow is still corrected and held within ~2 frames, at ~1.6 writes/sec instead of ~56; a
pane starting 2 s behind is re-seeked exactly once. The OSD clock and tracking markers update at
20 Hz rather than at the decode rate — deliberate, and the same rate the readout panel has always
used. Regression coverage is in `tests/test_playback_smoothness.py`; the golden sync tests are
untouched and passing.

## 2026-07 · D-054 · Plots repaint at 30 Hz and stay visually plain

**Context:** video stayed choppy after D-053 with 4+ cameras. Profiling the plot pane separated
two costs that had been conflated. Advancing the sweep *state* on a 60 Hz tick is cheap — 0.23 ms
at 16 rows. Repainting the scene is not: 7.8 ms at 16 rows, 14.9 ms at 32. That repaint runs on the
same UI thread that must call `paintGL()` for every video pane, and it was being triggered on every
single tick. Measured share of the UI thread consumed by the plot alone:

| rows | before | after |
|---|---|---|
| 4  | 17 % | 10 % |
| 8  | 25 % | 14 % |
| 16 | 39 % | 23 % |
| 32 | 74 % | 45 % |

At 32 rows the plot was taking three quarters of the UI thread, leaving the video panes nothing to
present with. That is the choppiness.

**Decision:**

1. `PlotPane.set_cursor()` still runs on every 60 Hz tick and time still advances at the full tick
   rate, but the per-channel graphics-item updates are throttled to `_CURSOR_REPAINT_HZ` (30 Hz).
   A page boundary changes *what* is drawn and is never deferred. `set_cursor(immediate=True)`
   bypasses the throttle; `Player` passes it for the discrete events (seek, pause, frame step)
   that already bypass the readout rate limit.
2. The due-check carries half a tick of slack (`_CURSOR_REPAINT_SLACK_S`). Ticks land on a 16.7 ms
   grid; without slack a repaint due to the microsecond is deferred a whole further tick and the
   real rate beats down to ~22 Hz.
3. **Plots stay plain. Decorative shading is not added back.** The per-page `retained_fill`
   (an alpha-blended `FillBetweenItem` tinting the data about to be overwritten) is removed; the
   previous page keeps its min/max outlines as thin pens. No gradients, shadows, glows, or
   decorative alpha layers may be introduced in plot rows. Anything drawn on a plot row must carry
   information, because everything drawn there is repainted while video is trying to present.
4. Per-tick allocation is not acceptable in the sweep path: the eraser `QBrush` is cached against
   the palette instead of rebuilt per row per tick, and the page label is only re-set when its
   text actually changes.

**Alternatives rejected:** throttling `set_cursor` itself (would break the D-043 guarantee that
authoritative time advances at 60 Hz, and the hot-path test that asserts it); moving plots to a
second thread (Qt graphics are main-thread only); dropping the sweep's retained page entirely
(it is the affordance that makes Sweep mode readable).

**Consequences — measured, and one of them is negative:** removing the alpha fill did **not** make
individual repaints cheaper; replacing it with a second outline pen made them ~20 % dearer
(12.4 ms → 14.9 ms at 32 rows). The entire win came from repainting half as often. The fill is
still gone because §3 is a standing policy, not a performance claim. If plot cost needs cutting
further, the next lever is the row count and the retained page's second outline, not more shading
removal. The envelope fill between `curve` and `envelope_upper` is **data** — the min/max range of
decimated samples, the only thing showing true signal excursion at 50 kHz — and is deliberately
retained. Covered by `tests/test_playback_smoothness.py`.

## 2026-07 · D-055 · The sweep write-head band is removed; the cursor is a plain line

**Context:** each plot row drew a yellow `cursor_line` at the sweep phase *and* a `sweep_eraser`
`LinearRegionItem` — a dark band from `phase` to `phase + max(window*0.006, 0.002)` — immediately
beside it, to imitate an oscilloscope write head separating new data from the page being
overwritten. On screen this reads as two cursors: a line with a blinking dark companion trailing
it, and the band's width scales with the window so it is wider on longer pages.

**Decision:** the band is removed. The boundary between new and retained data is the cursor line
itself. The plot cursor is a plain vertical line with no companion marks, no animation, no
easing, and no fade. Per D-054 §3 this is a standing policy, not a one-off cleanup.

**Alternatives rejected:** narrowing or dimming the band (it would still be a second moving mark);
making it a preference (a toggle for a decoration that costs a `LinearRegionItem` repaint per row
per frame is not worth the setting, the code path, or the test).

**Consequences:** one fewer graphics item per row, and one fewer `setRegion` + `setBrush` pair per
visible row per repaint. Measured effect on repaint cost is small (14.9 ms → 14.5 ms at 32 rows,
~3 %) — the change is primarily a correctness-of-appearance fix, and it is reported as such rather
than dressed up as a performance win. `test_live_sweep_retains_only_the_previous_page_until_overwritten`
now asserts the cursor position where it used to assert the band's region.

## 2026-07 · D-056 · Fonts are read from the platform, never asserted

**Context:** re-confirmed while auditing UI cost. Test runs emit
`Populating font family aliases took ~100 ms … missing font family "Sans Serif"`, which looks like
a startup cost the application is paying.

**Decision:** it is not, and no font handling changes. `theme._system_font()` captures
`QApplication.font()` — the platform font, `.AppleSystemUIFont` on macOS — and monospace readouts
use `QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)`. AvialSync ships no font files,
registers nothing with `QFontDatabase.addApplicationFont`, and names no family literal anywhere.
`set_font_family()` only re-applies an already-resolved platform family so a widget keeps its role
through application font scaling.

**Evidence:** with the real `cocoa` platform the app font is `.AppleSystemUIFont` and **no** font
message is emitted. The warning appears only under `QT_QPA_PLATFORM=offscreen`, whose plugin has
no platform font theme and falls back to the `"Sans Serif"` alias. It is an artifact of the
headless test environment and must not be "fixed" by hardcoding a family — doing so would
override the user's system font choice, which is exactly what this design avoids.

## 2026-07 · D-057 · One trace per row, drawn as an interleaved min/max polyline; Scope is the only live presentation

**Context:** two follow-ups from D-054/D-055 review of a live screenshot.

First, a row still showed a shaded band around the bright line. That band was an
`envelope_fill` `FillBetweenItem` spanning `curve` (the per-column **minimum**) and an invisible
`envelope_upper` (the per-column **maximum**). So the bright line users read as "the signal" was
actually the minimum, and the peak of a spike lived only in the shading on top of it — visible in
the reviewed screenshot as a trace peaking at ~26.5 with the band reaching ~29.

Second, the header offered two live presentations, `Sweep` and `Scope`, differing only in whether
the previous page stayed drawn underneath the new one. Only Scope is wanted.

**Decision:**

1. A row draws **one** curve. `refresh_channel_plot` interleaves each decimated column's min and
   max into a single polyline — `(x, min)`, `(x, max)` per column — which strokes one vertical
   span per pixel column and connects them, the way an oscilloscope or audio waveform is drawn.
   `envelope_upper` and `envelope_fill` are deleted. Three items become one, nothing is
   alpha-blended, and **no peak is lost**: the range that used to require the fill to see is now
   in the stroke itself. Gap columns carry NaN at both ends so `connect="finite"` breaks the line
   rather than drawing across.
2. `PlotPresentation.SWEEP` is removed along with `retained_curve`, `retained_upper`, and
   `retain_channel_plot`. `SCOPE` is the only selectable live presentation; `REVIEW` remains the
   automatic paused/scrubbing state and is not user-selectable. The saved
   `plot/live_presentation` default becomes `scope`; an existing `"sweep"` setting falls back
   through the existing `ValueError` guard.
3. A visible row is now exactly two items: the trace and the yellow cursor line.

**Alternatives rejected:** keeping the fill (it hides the fact that the bright line is a minimum,
and it is the shading that was objected to); dropping the upper boundary and drawing the minimum
alone (fastest, but it silently shortens every peak — a spike of 100 would have drawn as 0 in
`test_decimated_plot_preserves_minimum_and_maximum_envelope`); drawing the column midpoint (a
single honest-looking line that still discards both extremes).

**Consequences — measured.** UI-thread share taken by the plot, 60 Hz-repaint original → now:
4 rows 17 % → 8 %, 16 rows 39 % → 21 %, 32 rows 74 % → 42 %. `load_channels()` for 64 channels
dropped from 713 ms to 550 ms (23 %) because a row builds fewer graphics items. Per-*repaint* cost
is not lower than the original (12.4 ms → 13.9 ms at 32 rows): the interleaved curve has twice the
vertices of the old single boundary line, and that roughly offsets deleting the fill. As with
D-054, the wall-clock win comes from repainting half as often, not from removing shading — recorded
so nobody re-adds a fill expecting it to be free. `test_decimated_plot_preserves_minimum_and_maximum_envelope`
now asserts the spike survives by reading the one curve, which is a stronger guarantee than before.

## 2026-07 · D-058 · The pyramid query fills the point budget instead of undershooting it by up to 16x

**Context:** traces looked jagged and blocky rather than following the sampling rate. It was neither
the data nor the min/max rendering of D-057. `PyramidReader.query` chose the *first* stored level
whose point count fit the budget. Levels step by 16 (`LEVELS = [1, 16, 256, 4096]`), so the result
routinely fell far below the budget — the plot was handed a fraction of the columns it had pixels
for, and long straight segments between sparse min/max extremes is what "jagged" looks like:

| samples in window | columns drawn (before) | px per column @1400 px | columns (after) |
|---|---|---|---|
| 1 500 | 93 | 15.1 | 750 |
| 50 000 | 195 | 7.2 | 1 041 |
| 1 000 000 | 244 | 5.7 | 1 302 |

The same search also had a fall-through that returned the coarsest level *unconditionally*, so a
180 M-sample recording returned **43 945 points** — far past the budget and straight into
pyqtgraph, against ARCHITECTURE rule 4.

**Decision:** take the coarsest stored level that still holds *at least* `max_points` (which bounds
the read to under `16 * max_points`), then aggregate that down to the budget with the existing
`_aggregate_pyramid_level` / `_aggregate_gap_mask` helpers. A window whose raw samples already fit
is returned untouched — exact samples, `vmin == vmax`, no envelope at all. The budget is now a hard
ceiling in both directions.

**Alternatives rejected:** adding more stored levels, e.g. a 4x step (multiplies sidecar size and
build time for the same result); lowering `point_budget_for_width` to make the undershoot less
visible (draws less of the signal, which is the complaint); rendering the column midpoint (smooth,
but discards both extremes and hides spikes — see D-057).

**Consequences — a real trade-off, recorded rather than buried.** `test_bench_four_channel_window_refresh`
improved 6.6x (6 195 us → 928 us) because a refresh no longer pushes tens of thousands of points
into pyqtgraph. `test_bench_pyramid_query` **regressed 10x** (8.9 us → 89 us) because the query now
does the aggregation the plot layer used to force downstream; it sits at 1.8 % of its declared 5 ms
budget, so the gate passes with wide headroom, and the composite operation is what got faster.

Repaint cost rose with resolution, because drawing more of the signal costs more: at 16 rows,
7.1 ms → 12.3 ms per repaint (21 % → 37 % of the UI thread at 30 Hz). A measured sweep of
columns-per-pixel at 16 rows: 1.0 → 13.7 ms, 0.5 → 9.9 ms, 0.25 → 7.2 ms. **One column per pixel is
kept.** Below that the trace is visibly under-resolved, which is the defect this entry fixes; buying
back UI-thread time by drawing less of the signal is not a trade this project makes. Sessions with
very many plot rows should hide rows rather than have every row drawn wrong.

## 2026-08 · D-059 · Shutdown is fault-isolated and ordered; the playhead keys are reserved

**Context:** two reported defects, plus a third found while reproducing them.

*The window sometimes would not close.* `closeEvent` ran its teardown steps in bare sequence. A
raise in any step skipped every later one — including `video_grid.shutdown()`. Each pane owns a
libmpv event thread that outlives its widget, so a stranded pane keeps the process alive after the
window hides. The trigger is state-dependent, which is why it was intermittent:
`_release_mpv_render_context` called `widget.makeCurrent()` *outside* its `try`, and that raises on
a `QOpenGLWidget` whose surface was never created or is already gone.

*Playhead keys stopped working after some operations.* Qt offers every key to the focused widget as
a `ShortcutOverride` before running a window shortcut. Probing all 37 focusable widgets in the
window showed exactly two classes accept that offer: `QLineEdit` and `QAbstractSpinBox`, and they
take Space, Left, Right, Home and End. Both are one click away — the transport's time field and the
sweep-length spin box — so a single click silently disabled playback control.

*The final autosave wrote a session with no videos.* `_build_session_state()` reads
`video_grid.panes`, and `closeEvent` called `video_grid.shutdown()` — which clears them — first.
Measured directly: two open videos, zero written. Every close with a session open discarded the
user's video list.

**Decision:**

1. Every `closeEvent` step runs through `_close_step`, which logs and continues. Closing is the one
   path with no later chance to recover, so no single failure may abandon the rest.
2. State is captured before anything is torn down: geometry and the final autosave run first, and
   libmpv teardown runs last.
3. `VideoGrid.shutdown()` isolates each pane, so one pane's failure cannot strand the next pane's
   event thread. `_release_mpv_render_context` guards `makeCurrent` and `doneCurrent` too.
4. Space, Left, Right, Home, End, comma and period are reserved for the playhead across the window
   via an application-level `ShortcutOverride` filter. Two exceptions: a text editor the user is
   part-way through typing into keeps its caret keys (`QLineEdit.isModified()`), so correcting a
   half-entered timecode still works; and the filter never applies outside this window, so a
   dialog's editors keep everything.
5. **Space is never returned to an editor.** No timecode and no number contains one.
6. The filter is removed in `closeEvent`. A filter installed on the `QApplication` outlives the
   widget that installed it, and a destroyed window left in that chain aborts the process on the
   next key event.

**Alternatives rejected:** restoring focus to a neutral widget after each operation (only fixes the
paths someone remembers to wire, and the defect is that focus is *somewhere unexpected*);
`Qt.ShortcutContext.ApplicationShortcut` (does not change which widget wins a ShortcutOverride, and
would leak the shortcuts into dialogs); giving the editors `NoFocus` (they must be typeable).

**Consequences:** `test_entered_time_editor_returns_focus_to_playback_surface` asserted
`received == []` for Space pressed inside an editor — it encoded the defect as the contract. Its
real subject, that accepting a value returns focus to a playback surface, is unchanged and still
asserted; only the Space expectation was corrected. Covered by `tests/test_close_and_focus.py`.

## 2026-08 · D-060 · Plot rows are built in time slices, so a load never takes the UI thread

**Context:** reported as "drag and drop is not working" plus "many UI blockages". Drag and drop was
measured to be fine: with the correct enter-then-drop sequence, every one of ten candidate targets
routes exactly once. The real fault is that `PlotPane.load_channels()` built every row in one call
at ~8-12 ms of Qt widget construction each — 128 ms for 16 channels, 550 ms for 64, worse on
Windows with real data. During that the window processes no events at all, so drops, playback keys
and the close button all appear dead. "Drag and drop is broken" was a symptom of the freeze.

**Decision:** rows are queued and built in `_ROW_BUILD_SLICE_S` (12 ms) slices, with
`QTimer.singleShot(0, ...)` returning control to the event loop between them. Qt graphics objects
must be created on the UI thread, so the work cannot move to a worker; slicing is the available
mechanism. Supporting parts:

* Each slice loads pyramid data for only the rows it just built. Leaving all 64 to the end made
  completion a 62 ms hitch; it is now 5 ms.
* A new row gets its X range **before** it is linked. An X link only propagates on a *change* of
  the master's range, so a row linked later kept its construction default. Setting the range after
  linking is worse: it feeds back through the link and rescales the master.
* `_finish_loading` activates the graphics layout before configuring the shared range. pyqtgraph
  maps a link through the two views' *pixel* geometry, and a row created in the same call has not
  been laid out, so the final row of every load got a wildly wrong range.
* `_configure_shared_x_range` is **not** called per slice — it is O(rows), which made the load
  quadratic and measurably slower (1261 ms) as it became more responsive.
* `cancel_pending_rows()` runs in `closeEvent`. A close must never wait for construction it no
  longer needs, and a queued slice must not fire into a pane being destroyed.
* `channels_loaded` lets `MainWindow` re-apply exact reader-derived bounds once every row exists;
  until then the import worker's bounds stand in. `rows_pending` reports progress so a partial plot
  is not mistaken for the whole thing.
* `wait_for_pending_rows()` exists for callers that genuinely need every row now — tests and
  session restore. Interactive loads must not use it.

**Measured, 64 channels.** First pass: event-loop turns serviced went from 0 to 35, worst single
UI block ~550 ms → ~89 ms. Three further changes took it the rest of the way:

* the slice stops before the *next* row would overrun, not after one already has — checking
  afterwards let a slice run to roughly twice its budget;
* each row's pyramid data loads inside the timed region, so the budget covers it;
* completion runs in its own event-loop turn rather than on the tail of the last slice, which had
  been making one block out of two.

`_ROW_BUILD_SLICE_S` was then chosen by measurement rather than reasoning: 12 ms gave a 31-38 ms
worst block, 5 ms was no better (39 ms), and 8 ms won on every axis. Final: **worst single UI block
18-37 ms** (from ~550 ms), event-loop turns 55-64, total load 614-946 ms against 550 ms originally.
A slice always builds at least one row, so a single expensive row sets the floor — the worst case
cannot go below one row's cost by shrinking the slice further.

**The load is slower on purpose** — yielding costs wall-clock, and a responsive window during a
one-second load beats a frozen one during half a second. Verified interactively: Space and Home
reach the playhead mid-load, and closing mid-load is accepted in 3 ms with the queue abandoned.

Both deferrals use `QTimer.singleShot(0, self, slot)` — the context-object overload. Without it Qt
fires the callback into a destroyed `PlotPane` and raises `Internal C++ object already deleted`,
which surfaced as two benchmark failures.

**Alternatives rejected:** a worker thread (Qt graphics objects are main-thread only);
`QApplication.processEvents()` between rows (forbidden by AGENTS, and it re-enters arbitrary
handlers mid-construction); building rows lazily as they scroll into view (the rows must exist for
bounds, readout and annotation wiring).

## 2026-08 · D-061 · Panes keep their share of the window; controls keep their size

**Context:** resizing the window did not rescale the workspace. `QSplitter` distributes only the
*delta* of a resize, by stretch factor, and a pane already sitting on its minimum absorbs none of
it — its sibling takes the entire change. Measured on the built window:

| window | video : plots | video : 3D |
|---|---|---|
| 1280x800 | 34 : 66 | 59 : 41 |
| 1000x600 | 47 : 53 | 47 : 53 |
| 2000x1200 | 29 : 71 | 61 : 39 |

The drift is one-way: growing the window back did not restore the ratio, so a session accumulated
skew every time the window changed size. Two floors caused the pinning — the empty video area's
drop-target placeholder (`lbl_empty`, a hard 200 px minimum height) and the 3D pane's header row
(406 px minimum width).

Separately, `_apply_default_splitter_sizes` never took effect. Its pixel counts were discarded by
the first real resize, so what a fresh profile actually got was decided by whichever pane had the
largest minimum — for the vertical split, the placeholder above.

**Decision:**

1. `ui/pane_proportions.py` reallocates each managed splitter's whole span by remembered fractions
   on every window resize, clamping to minimums and re-sharing what is left. Managed: the
   workspace/Data Streams, video/plots, and video/3D splitters.
2. **Panes scale; controls do not.** No button width, icon, font size, or label text changes with
   the window. This was the user's explicit constraint and it is not to be relaxed into a "UI scale
   factor" later: text that resizes with the window is a different product decision, and a
   measurement tool whose readouts change size is worse, not better.
3. The inspector column (`_h_splitter`) is deliberately **not** managed. A source list that widens
   with the monitor only takes width the media panes want.
4. The remembered ratio is always one the layout actually produced. A drag records the user's
   choice; restoring a session records what was restored; a visible pane measuring zero is refused,
   because that is a layout that has not happened yet and recording it pins that pane forever.
5. First-run defaults are ratios, not sizes: the same numbers seed `setSizes` and the proportion
   store, and only the store survives the first resize.
6. The placeholder's 200 px minimum becomes a preference, not a floor. An empty video area is still
   readable as a drop target (`VideoGrid` minimum height 72) without dictating how the window's
   height is shared.

**Consequences:** proportions now hold exactly from 2000x1200 down to the window's minimum, and a
shrink-then-grow returns to the original arrangement. Reallocation is coalesced at 16 ms, so a
drag-resize costs one relayout per frame rather than one per pixel of mouse travel.

Remaining floors are chrome, left untouched under decision 2: the window cannot be narrower than
**966 px**, set by the Data Streams header row (764 px) plus the inspector (198 px), with the
transport's timeline row close behind at 680 px. Below ~1280 px the 3D pane also stops scaling, held
at its own header's 406 px. Narrowing further requires shortening or wrapping those rows.

**Alternatives rejected:** scaling control metrics and fonts with the window (rejected by the user:
buttons, icons, and text must not change); applying proportions only when the resize settles (the
layout visibly snaps on release); trusting `QSplitter` stretch factors alone (they distribute the
delta, which is the bug).

## 2026-08 · D-062 · Background workers are destroyed on the UI thread, never inside their own

**Context:** the staged-bundle release gate (`packaging/smoke_test.py --demo`) hung permanently
instead of failing. `sample` on the stuck process showed a two-thread cycle:

| thread | holds | waits for |
|---|---|---|
| worker `QThread` | a Qt signal/slot mutex (inside `~QObject`) | the GIL, via PySide's `disconnectNotify` |
| UI thread | the GIL | a Qt signal/slot mutex, closing a `QProgressDialog` |

`QObject::~QObject` severs the object's connections while holding one of Qt's **131 pooled**
signal/slot mutexes — pooled by object address, so two unrelated objects share a mutex whenever
their addresses collide. PySide overrides `disconnectNotify` on every wrapper, so severing a
connection calls `PyGILState_Ensure`. Destroy a worker on its own thread and that sequence runs
there; a UI thread inside any PySide virtual dispatch holds the GIL and can be waiting on the
colliding mutex. Neither side can yield.

The workers were reaching that state through `worker.finished.connect(worker.deleteLater)` and
`thread.finished.connect(worker.deleteLater)`. Both signals are emitted **in the worker thread**,
and the worker was moved there, so both connections are *direct*: `deleteLater()` posted a
`DeferredDelete` to the worker's own event loop, which then ran the destructor there.

Because the trigger is an address collision, the hang was intermittent — about one demo launch in
six from source, and roughly half of frozen-bundle runs.

**Decision:**

1. No worker moved onto a `QThread` is `deleteLater`-ed from a signal that thread emits. Every
   owner already had a UI-thread slot (`_on_*_thread_finished`, `JobManager._on_thread_finished`,
   `SyncWizard._on_thread_finished`) that drops the registry reference; that release — on the UI
   thread, where the GIL is already held — is now the only one, which is what those slots'
   docstrings already claimed.
2. `MainWindow._import_worker` is declared in `__init__` and cleared in
   `_on_import_thread_finished`, so the import worker follows the same rule.
3. `tests/test_worker_thread_teardown.py` fails on any reintroduction of the pattern.

`deleteLater` on the `QThread` objects themselves is unaffected: a `QThread` lives in the thread
that created it, so those connections are queued onto the UI thread already.

**Evidence:** 1/6 source runs hung before; 0/40 after. Full suite 705 passed.

**Alternatives rejected:** deleting the worker from the UI thread with `deleteLater` (it always
posts to the object's *own* thread, which by then is dead — the event is never processed);
`moveToThread` back to the UI thread on completion (an object cannot be pushed from another
thread); joining every worker in `closeEvent` (D-059 established that closing must never block on
a background job).

## 2026-08 · D-063 · A time-span change requeries rows in slices; a page flip does not

**Context:** P4.6's exit criteria require the populated plot to meet the BLUEPRINT.md budgets, but
no benchmark covered the plot rows, so the criteria could not be evaluated. Adding them
(`tests/benchmarks/test_bench_plot_pane.py`) showed the cursor tick, resize storm, and row-build
slice all inside budget, and one metric outside it:

| 128 channels, changing the shared time span | mean | max |
|---|---|---|
| before | 38 ms | 253 ms |
| after | 28 ms | 32 ms |

against a 30 ms hard ceiling for any UI-thread callback. Row *construction* was already sliced
across event-loop turns (D-060); the requery that follows a span change was not, so it refreshed
all 128 rows in one callback. `PlotSweep`'s drag timer coalesces slider drags, so this was a hitch
per commit rather than per slider step — but 128 channels is a documented target workload
(PLOT_UX_PLAN.md §15).

**Decision:**

1. `PlotPane.update_plots(sliced=True)` refreshes queued rows for one `_ROW_BUILD_SLICE_S` budget
   and hands the rest back to the event loop, reusing the row-building slice mechanism.
2. Only `_on_window_changed` asks for it. **A playback page flip stays atomic**: rows that changed
   page in different turns would briefly disagree about which page they show, which is a
   correctness defect, not a slower redraw. This is the whole reason slicing is opt-in rather than
   the default for `update_plots`.
3. Each slice re-reads the current window, so a span arriving while a refresh is in flight lands on
   the remaining rows instead of being drawn at the superseded span and corrected afterwards.
4. `cancel_pending_rows` clears the refresh queue too — a queued slice must not outlive the pane
   (D-060's lesson applied to the new queue).

**Evidence:** 89 of 128 rows refresh in the callback and 39 are deferred, all of which complete;
`tests/test_ui_plot_sliced_refresh.py` pins deferral, completion, newest-span-wins, page-flip
atomicity, and cancellation.

**Follow-up, same phase:** profiling the remaining ~28 ms showed it was *not* the geometry of link
propagation, which was the obvious suspect and the wrong one. The single largest cost was
`QGraphicsTextItem.setHtml` — 2048 calls for eight span changes — because every range change makes
pyqtgraph recompute each axis's SI prefix and re-render its label. Two of those were waste:

- the left axis carries authored text (name, unit, fitted range), so prefixing it both appends a
  scale factor to a label that already states its range and re-renders it on a hot path;
- only the last visible row shows a bottom axis, yet all 128 recomputed one.

Disabling auto SI prefixing on the left axis, and on every bottom axis that is not the one on
screen, took the callback from 27 ms to **21.7 ms** with no visible change. What is left is
pyqtgraph applying the range to each ViewBox, which is irreducible per row short of abandoning the
shared X link that PLOT_UX_PLAN.md §14 requires.

**Alternatives rejected:** slicing `update_plots` unconditionally (breaks page-flip atomicity during
playback); raising the ceiling to fit the measurement (the budget is the requirement, not the
result); dropping the X-link to avoid propagation (one shared X range is the point of the layout).

## 2026-08 · D-064 · Deferred UI work either runs synchronously or carries a context object

**Context:** the first CI run that reached the test matrix died on Linux/Python 3.11 with SIGSEGV,
exit 139, inside `theme.apply_font_size`. `apply_font_size` handed its widget walk to a zero-delay
`QTimer.singleShot` with no context object. That callback can run after the widgets it walks — or
the `QApplication` itself — have been torn down, and `QApplication.allWidgets()` then returns freed
pointers. Dereferencing one kills the process instead of raising, so the traceback names the test
that happened to be running rather than the code that scheduled the work.

This is the same failure mode as D-062, reached by a different route: there, a worker was destroyed
inside its own thread; here, a callback outlived its subjects. Both are "work scheduled without an
owner".

**Decision:**

1. Deferred UI work must either run synchronously, or be scheduled with the context-object overload
   `QTimer.singleShot(interval, owner, callback)` so Qt drops it when the owner dies.
2. `apply_font_size` runs synchronously. The deferral existed to coalesce rapid preference changes,
   which a menu action does not need; `setFont` has already propagated by that point, so there was
   nothing to wait for. The request counter that discarded stale callbacks went with it.
3. `shiboken6.isValid` still guards each widget inside the walk, because applying a font can free a
   later entry in the same pass. It is not sufficient on its own: the first fix filtered the list
   with it and the crash simply moved into `allWidgets()`, since *producing* the list is what
   dereferences freed memory.

**Evidence:** the whole matrix — lint, docs, and 3 operating systems x 2 Python versions — passed
for the first time in this repository's history on the commit that removed the timer.

**Alternatives rejected:** keeping the deferral behind `isValid` (already tried; the crash moved
rather than went away); passing `app` as the context object (the application outlives the widgets,
so it drops nothing); catching the fault (a segmentation fault is not catchable in Python).

## 2026-08 · D-065 · Widget snapshots are rooted in the window trees and taken with the collector paused

**Context:** D-064 removed the deferral that let `apply_font_size`'s widget walk outlive its
subjects, and recorded that filtering with `shiboken6.isValid` "is not sufficient on its own …
*producing* the list is what dereferences freed memory". That residual hole stayed open, and it
fired: a macOS runner died with `Fatal Python error: Segmentation fault` inside `_live_widgets`,
on the line that builds the list, mid-way through the test session.

The mechanism is not a Qt lifetime bug. `allWidgets` copies a pointer list in C++ and then hands
the pointers to Python one at a time, and wrapping each one allocates. An allocation can trip the
cyclic collector; collecting a cycle that owns a parentless widget runs `~QWidget` on it and on its
children; and the rest of the already-copied list still points at them. The next wrap reads freed
memory. `isValid` cannot arbitrate, because it needs a wrapper — which is precisely what the
crashing step produces. That the fault is timing- and allocation-dependent is why it appears on one
runner and not another, and why it is not reproducible on demand.

**Decision:**

1. Any snapshot of Qt-owned widget pointers is taken with Python's cyclic collector held off, and
   the collector's prior state is restored afterwards. Nothing can be freed while Qt is mid-handover.
2. The snapshot is rooted in `topLevelWidgets()` plus `findChildren`, not in Qt's global widget set.
   Coverage is identical — a parentless `QWidget` is a top-level window in Qt, so every widget is a
   window or a descendant of one — while the pointers Qt hands over drop from every widget the
   process has ever made to the handful of live windows. A child reached through its parent is alive
   by construction, since a destroyed `QObject` leaves its parent's child list as it dies.
3. `isValid` still guards the walk that follows the snapshot, unchanged from D-064: applying a font
   can free a later entry, and by that point the entries are wrappers, which is what it can answer for.

**Evidence:** the crash is a SIGSEGV, so it cannot be asserted on — a test that provoked it would
kill the run rather than report a failure. `tests/test_theme_tooltips.py` pins the properties that
make it impossible instead: the snapshot is taken with collection off, the collector is left as it
was found (both when it was on and when a caller had already disabled it), and the walk still
reaches nested and parentless widgets.

**Alternatives rejected:** flushing `DeferredDelete` before the walk (a widget awaiting deletion is
still alive; it is not the one that gets freed); keeping `allWidgets` and widening the `isValid`
filter (D-064 already tried and recorded that the crash moves rather than goes away); disabling the
collector for the whole of `apply_font_size` (the font walk is thousands of `setFont` calls, and
suspending collection across all of them trades a crash for memory growth).

## 2026-08 · D-066 · MainWindow behaviour lives in controller modules of plain functions

**Context:** `ui/main_window.py` reached 2884 lines against the ~500-line ceiling in AGENTS.md,
owning drop routing, session persistence, import orchestration, video queueing, export, snapshots,
region statistics, sync, menus, and shortcuts at once. The post-refactor repair plan (retired
2026-08-03, its leftovers folded into HANDOUT.md) specified the
split but not the mechanism, and the obvious mechanisms both break things: controller *objects*
would have to re-own every Qt connection, and mixin classes would hide which file a method comes
from while leaving `self` ambiguous.

**Decision:** each responsibility moves to a module under `ui/controllers/` as plain functions whose
first parameter is the window. `MainWindow` keeps one thin method per function, so every Qt
connection, virtual override, and existing test target still resolves against the window itself.

Two rules make this safe and are not optional:

1. Moved code addresses the window as `window` where it said `self`, and nothing else changes.
2. Moved code calls **the window's** methods (`window._start_drop_scan(...)`), never the sibling
   module function. A test that replaces `window._start_drop_scan` must still intercept the call;
   calling `drop_controller.start_drop_scan` directly would bypass the patched instance attribute
   and silently defeat the tests that pin this behaviour.

**Alternatives rejected:** controller classes owning their own Qt connections (re-wires signals the
refactor is supposed to leave untouched); mixin classes (`self` keeps working, but method
resolution becomes implicit and mypy loses the receiver type); moving methods without leaving
delegators and updating call sites (breaks instance-level monkeypatching and every `@Slot`).

**Consequences:** `main_window.py` is 1751 lines and now holds widget construction, the
menu/shortcut table, and controller wiring. Crossing the module boundary made three latent
defects visible to mypy that class-local assignment had hidden — `_aol_camera_fps`,
`_aol_anchor_epoch`, and `_progress_dialog` were created inside the methods that set them and read
by others; all three are now declared in `__init__`. Adding behaviour to the window means adding it
to a controller, not to `MainWindow`.

## 2026-08 · D-067 · `read_all_chunks` is an optional bulk-ingest extension, never part of API v1

**Context:** the plugin ABCs are frozen as API v1 (§4) and `read_chunks(ch)` is the mandatory
ingest path — the importer pulls one channel at a time so a 50 GB file never has to fit in RAM.
For a format parsed in a single pass that is quadratic work: an 80-channel CSV is re-parsed 80
times, once per channel, to produce data one pass already had in hand.

`read_all_chunks` was added to close that gap and is implemented by `csv_loader`,
`tracking_loader`, and `aol_eks_loader`. It shipped undocumented — absent from ARCHITECTURE.md
and from DECISIONS.md — while `engine/importer.py` selects it by name at runtime. A frozen
contract with an undocumented extension point is worse than either: a plugin author reading §4
cannot know the faster path exists, and a future agent reading only the importer cannot know
whether omitting the method is legal.

**Decision:** `read_all_chunks` is an **optional additive extension**, documented in §4 and
explicitly outside API v1. `TimeSeriesSource` does not declare it and must not grow it. The
importer discovers it duck-typed (`getattr(loader, "read_all_chunks", None)`) and falls back to
per-channel `read_chunks` whenever it is absent. Implementing it is a performance choice, never a
compatibility requirement, and a plugin that never heard of it stays fully supported.

A loader that does offer it owes the same guarantees `read_chunks` owes — time ordering,
keep-last duplicates, NaN and sentinel handling — plus one more: every chunk carries every
declared channel, aligned on the same rows. Both paths must produce byte-identical caches for the
same input; that equivalence is what makes the fallback safe.

**Alternatives rejected:** adding it to the ABC as an abstract method (breaks every existing
third-party plugin and forces single-pass semantics onto formats that cannot provide them);
adding it as a concrete ABC method defaulting to `NotImplemented` (still enlarges the frozen v1
surface); leaving it undocumented (the status quo this entry closes).

**Consequences:** §4 now shows the method with its contract and its "not part of v1" status. The
two importer paths (`_build_bulk_channels`, `_build_channel_by_channel`) are a permanent pair, not
a migration — neither is deprecated, and a change to one needs the same change proven in the other.

## 2026-08 · D-068 · A recording folder is laid out by a plugin, never by the application

**Context:** AGENTS rule 5 requires every data source to arrive through the plugin ABCs and forbids
special-casing formats in application code. The AOL session folder violated that outright.
`engine/drop_worker.py` imported `is_aol_session` by name, and 250 lines of that file knew one lab's
directory layout: which files are cameras, which are 3D pose, which are per-camera 2D overlays, how
their start epochs rebase onto the encoder's seconds-since-midnight axis. `ui/batch_import_dialog.py`
listed AOL loaders in a hardcoded label table. A second lab with a comparable folder could not be
supported without editing the drop path, which is the opposite of the extension story the project
sells.

The mechanism was worse than the coupling. Session-wide settings — camera fps, anchor epoch,
skeleton — were smuggled to the UI as a fake `Path("virtual://aol_session_setup")` row inside the
list of file candidates. Every consumer had to recognise and strip it, and the one that forgot leaked
a non-existent file into the import dialog.

**Decision:** `core/source.py` gains `SessionSource`, an **optional** contract outside frozen API v1:
`can_open(dir) -> float` plus `scan(dir, registry) -> SessionLayout`. `SessionLayout` carries the
items *and* the session-wide settings as typed fields, so the virtual-row hack is gone. Scanners are
published under a separate `avialsync.sessions` entry-point group and are also discovered from
drop-in plugin directories.

`drop_worker` now asks the registry which plugin claims a dropped directory and knows no format at
all; AOL's entire layout moved into `loaders/aol_session_loader.AOLSessionSource`, its first
implementation rather than a special case. Formats also name themselves for the import dialog via
`display_name`/`display_aliases`, so the UI holds no format table and a third-party loader is listed
exactly like a built-in.

**Alternatives rejected:** widening `TimeSeriesSource` to return multiple sources (breaks every
existing plugin and conflates one file with one folder); keeping the fan-out in `drop_worker` behind
a registry lookup (still leaves the application owning one lab's layout); a folder-claiming ordinary
loader, which already works but yields exactly one source and cannot express roles.

**Consequences:** a session plugin runs arbitrary third-party code on the scan thread, so a scanner
that raises is reported into `plugin_errors` and the folder falls back to per-file scanning — a
broken plugin must never make a folder unopenable. `find_best_session` is asked *before* per-file
resolution, so a claimed directory is never swept for loose files. Verified against the real
`09-35-24` session: identical 8 items, loaders, roles, and offsets to the hardcoded path, with the
virtual row gone. Do not reintroduce format knowledge into `engine/` or `ui/`.

## 2026-08 · D-069 · AGPL-3.0-or-later with a commercial licence — AMENDED by D-076
**Amended 2026-08 by D-076: the commercial licence and the CLA are dropped.** The AGPL-3.0-or-later
choice below stands and is the whole licence now. Everything the original text says about
sublicensing, dual licensing, and why the CLA was not optional no longer applies. Original text
follows.


**Context:** D-003 chose Apache-2.0 to enable commercialization. It does the opposite of what the
project now wants. Apache-2.0 lets anyone ship a closed derivative, host it as a service, or embed
it in an instrument they sell, with nothing flowing back — and it gives the copyright holder no
position from which to offer commercial terms, because there is nothing a customer needs to buy.

The goal is: the work stays open, derivatives stay open, and an organisation that cannot live with
that can negotiate instead.

**Decision:** AvialSync is dual-licensed. The public licence is **AGPL-3.0-or-later**, chosen over
GPL-3.0 because a hosted service is a realistic way to use this and the GPL would not require
publishing changes in that case. A **commercial licence** is available separately from the
copyright holder, documented at the foot of `docs/licensing.md` rather than advertised in the
README. Contributions are accepted under a CLA (`CLA.md`) that
grants the right to sublicense, which is the only thing that keeps the commercial option alive.

Verified before committing to it: every dependency is copyleft-compatible — PySide6 is LGPL-3.0,
python-mpv offers LGPLv2.1+, pyqtgraph is MIT, numpy/neo/xxhash are BSD, polars is MIT, and D-015
already requires LGPL builds of libmpv and FFmpeg. Copyright is held by one person across all 251
commits, which is what makes relicensing and dual licensing legally available at all.

**Alternatives rejected:** staying Apache-2.0 (no commercial position, no reciprocity); GPL-3.0
(leaves the hosted-service gap open); a source-available licence such as BSL or SSPL (not
OSI-approved, disqualifies the project from much academic and institutional use for no gain here).

**Consequences:** versions 0.1.0b1 through 0.1.0b5 were published under Apache-2.0 and stay that
way permanently — relicensing is forward-only, and those artifacts can be forked freely. Accepting
an outside contribution without the CLA silently forecloses commercial relicensing of every later
release containing it, so the CLA is not optional politeness. D-015's LGPL-only constraint on
bundled media is now a preference rather than a licence requirement; do not relax it without a
separate decision, since it also keeps the installers redistributable on the simplest terms.

A plugin written against the published `TimeSeriesSource`, `VideoSource`, or `SessionSource`
interfaces is a separate work and its author picks its licence. That boundary is deliberate: labs
must be able to keep a loader for a proprietary instrument format closed, or the plugin system
fails at its purpose.

## 2026-08 · D-070 · Ephys samples are read through neo; wall-clock anchoring is not

**Context:** An Open Ephys session drop produced no plotted ephys at all, and the video sat on a
timeline 110 s longer than the footage. Fixing it invited writing a direct Open Ephys reader —
numpy over `continuous.dat` is a short afternoon, and it sidesteps neo's dependency stack, which
has bitten this project before (a `quantities` predating NumPy 2, see the shadowing trap in
AGENTS.md).

That is the wrong trade. The value of one ingest path is that every acquisition system downstream
looks the same: one `ChannelInfo` shape, one chunk contract, one place a rate or a unit can be
wrong. A second reader for the format we happen to have data for today is a second place for all of
that to drift, and the next lab's Neuralynx or SpikeGLX folder gets nothing from it.

**Decision:** every ephys sample from an acquisition format comes through `neo`. `NeoLoader` is the
only time-series loader for acquisition formats, and a format-specific plugin may not read samples.
NWB is the sole container exception: its electrophysiology, imaging, behaviour, intervals and units
share one file and one declared clock, so its regular chunked NWB reader covers all of them (D-188,
D-189). A failure or cycle in neo/PyNWB never switches another acquisition format to a second sample
reader.

What neo does **not** model is deliberately excluded from that rule and lives beside it in
`loaders/open_ephys_format.py`:

- which directory *is* a recording (`structure.oebin`), because neo accepts any level of the tree
  and gives no way to enumerate recordings under a dropped folder;
- what wall-clock instant the acquisition clock started at, which exists only in the first line of
  `sync_messages.txt` — neo reports `t_start` on a free-running clock and knows nothing of epochs;
- which timezone the rig was in, derived from the recording's own local-time directory name against
  that UTC instant.

**Alternatives rejected:** a direct binary reader (a second ingest path, and nothing reusable);
teaching `NeoLoader` about `sync_messages.txt` (format knowledge in the generic loader, which is
the thing D-068 exists to prevent).

**Consequences:** neo's approximations are ours. It reconstructs sample times as
`t_start + i / rate` rather than reading `timestamps.npy`, which on a real 30 kHz recording differs
by 34 µs — one sample, constant, no drift. The session anchor is therefore also read through neo,
so streams and their wall clock agree; taking the anchor from `timestamps.npy` instead would offset
every stream from its own clock by that difference. If a recording ever needs true per-sample
timestamps, fix it in neo or add a documented override — do not open the file behind neo's back.

## 2026-08 · D-071 · One stream is one source; its channels share one stored clock

**Context:** A 32-channel 30 kHz headstage imported as 32 separate sources. Every one wrote its own
full-resolution `float64` timestamp array and its own gap mask, so a 13-minute recording whose raw
data is 1.5 GB produced a ~14 GB sidecar — over 6 GB of it the same timestamps written 32 times, and
6 GB of write time before anything could be plotted. Users read that as a hang, which is what it
looks like.

**Decision:** a session emits one `SessionItem` per acquisition stream, not per channel, and the
loader offers `read_all_chunks` (D-067) only when it has proved every selected channel sits on one
clock. `NeoLoader.read_all_chunks` is therefore an **instance attribute**, bound in `open()` and left
`None` when the selection spans several rates — a class-level method would have been probed by
`ImportWorker` and then silently interleaved two time bases.

The importer stores that shared array once: `_finalize_bulk_channels` hard links each channel's
`_t.npy` and `_gap.npy` to the single staged copy, falling back to a real copy on filesystems that
cannot link. These files are written once and only ever mmapped read-only, so a shared inode is
invisible to every reader.

Each stream is pointed at its **own** directory rather than at the recording, because
`CacheManager.get_cache_dir` names a sidecar after its source path alone. Streams sharing a path
would take turns invalidating one another's cache, and each import would rebuild what the last one
wrote. `NeoLoader` accepts `config["root"]` for this: the path is the source's cache identity, the
root is what neo opens.

**Consequences:** the same recording now costs ~7 GB instead of ~14 GB and imports in roughly half
the time. The remaining half is `float64` values for 16-bit samples; extending D-023's conditional
narrowing to the base `_v.npy` would halve it again, and needs its own decision and a cache-version
bump. Do not "simplify" the hard link back to `shutil.copyfile`, and do not make anything write to a
committed cache file in place — one in-place write would now corrupt every channel of the stream.

## 2026-08 · D-072 · A container's nominal frame rate loses to the rig's timestamp sidecar

**Context:** A machine-vision camera wrote 26 877 frames into an AVI declaring 30 fps CFR. It had
actually free-run at 45.77 Hz and dropped 9 073 frames, so the real footage spans 785 s and the
container claims 895 s. Playing it against ephys drifted apart by 110 s end to end, and no offset can
take that out because the error accumulates. Correcting the rate to the measured 34.2 fps average is
not enough either: with drops distributed through the recording, a single rate still leaves 51 ms RMS
and 1.14 s at the worst frame.

**Decision:** `VideoSource` gains an additive `exact_time_mapping()` returning per-frame
`(master_time, source_time)`, defaulting to `None` so frozen v1 plugins are unaffected. A loader
that knows when its frames were actually exposed returns that table, and `video_controller` installs
it exactly as it installs an accepted `SyncProposal` — validated first for equal length, finiteness
and strict monotonicity, because it arrives from a plugin and a non-monotonic table corrupts every
seek made through it.

An accepted or restored proposal outranks it. The user agreed to that mapping; silently replacing it
with what a sidecar claims would undo an explicit decision.

**Decision (placement):** the mapping fixes timing *within* a video. Where the video starts on the
session clock stays **declared**, never fitted: the filename gives it to about a second, and the
recording's own local/UTC evidence converts it. Matching the residual against a TTL line is a
synchronization proposal and needs user acceptance (D-030), so it belongs to the sync wizard and not
to a folder scan — even when, as here, the TTL is unmistakably the camera's own exposure strobe.

**Consequences (readout):** the rate fields in `VideoMetadata` must come from the mapping, not from
the container's presentation timestamps. Computed from the container they read "CFR 30.000 fps ·
measured 30.000" — true of the container, and the exact discrepancy the sidecar exists to correct.
`OpenEphysCameraLoader.video_metadata()` reports master-axis rates with `nominal_fps` left as the
container's claim, which is what that field is for. `displayed_frame_rate` takes the mapping's slope
so the OSD's "now" figure shares an axis with the range printed beside it (1.0 without a mapping, so
ordinary video is unaffected).

**Consequences:** a video whose wall clock cannot be resolved is placed at the recording's first
sample rather than at zero; the acquisition clock is not reset at record start, so zero would sit off
the front of every stream for no visible reason. `frame_times()` keeps returning container
presentation timestamps — it is source-time evidence used for frame stepping — and must not be
repurposed to carry master time.

## 2026-08 · D-073 · An import row is typed by its data, not by the plugin that reads it

**Context:** The review dialog's type column showed `display_name()` of whichever loader resolved
the row. Two consequences, both wrong in the same way — the column answered "who reads this" when
the user was asking "what is this":

- A camera routed through a session-specific loader read "Open Ephys Video". It is a video. Which
  rig recorded it is already in the row's own label, and repeating it in the type made an identical
  camera on two rigs look like two different kinds of file.
- Every stream of an acquisition recording comes through one reader, so an 18-channel IMU — Euler
  angles, acceleration, gravity, temperature — was typed "Electrophysiology Data" purely because
  neo is what reads it. Nothing about that stream is electrophysiology.

**Decision:** `display_name()` and `display_aliases()` name the **kind of data**, never a rig. A
reader that serves several kinds advertises each one as an alias, and a session picks between them
with `SessionItem.kind`; a declared kind must match a label its own loader offers, so the dialog
always has an entry to select. Every alias still resolves to the same loader, so what actually runs
is unchanged by the label the user sees.

This supersedes the `<System> <Kind>` convention added days earlier in the same branch, which had
codified AOL's habit rather than questioning it.

**Decision (consolidation):** `OpenEphysCameraLoader` is deleted. Timing a video from a per-frame
sidecar is not one rig's feature — machine-vision capture software commonly ships one — so it is a
config-driven capability of `VideoStandardLoader` (`frame_timestamps`, `start_time`). There is one
video loader again, named "Video".

**Consequences:** the sidecar is applied **only** when a session passes it in config, never
discovered from a same-stem file. A `<video stem>.csv` beside a video is at least as likely to be
pose output, and reinterpreting a DLC export as frame timestamps would silently rewrite the
timeline. A session knows the rig's convention and opts in; the loader never goes looking.

Names must stay unique across every registered plugin, aliases included — the dialog is a picker,
and two identical entries cannot be told apart. A test enforces it.

## 2026-08 · D-074 · A dropped frame is missing data, but it is not a gap

**Context:** One camera stored 26 877 frames of 35 950 exposures — a quarter of the take lost — and
nothing in the application said so. The natural question is why those do not appear as gaps.

Two independent reasons, both correct:

- A `VideoSource` never reaches `build_gap_mask`. Gaps are computed by `ImportWorker`, which
  handles time series; video goes through `video_controller` and is not sampled data.
- Even routed through it, the answer would be zero. `build_gap_mask` flags an interval above ten
  times the median. One dropped exposure makes an interval of *two* medians — 43.7 ms against a
  218.5 ms threshold — and on this recording the counter never skips more than one at a time, so
  the largest interval in 785 s is 43.71 ms. Nothing comes within a factor of five.

**Decision:** that behaviour stays. A gap means "no coverage here, do not draw across it". A
dropped frame leaves the timeline fully covered and every stored frame correctly placed by its
exact mapping; what is lost is temporal *resolution*, not alignment or coverage. Marking 9 073 of
them would bury the trace rather than inform it, and would misdescribe what happened.

**Decision:** the loss is reported as its own integrity fact instead. `VideoMetadata.dropped_frames`
carries the count, `IntegrityFlags.frames_dropped` raises the same warning affordance other
anomalies use, and Source Properties reads
``26877 recorded · 9073 dropped of 35950 (25.2%)``.

The count comes from the sidecar's **frame counter**, not its timestamps. That column had been
discarded as redundant, which is exactly wrong: timestamps alone cannot distinguish "a frame was
dropped here" from "the camera ran slower here", and the counter is the only record that those
exposures happened at all. A counter that restarts or runs backwards reports zero rather than a
nonsense figure.

**Consequences:** `read_frame_timestamps` returns `RecordedFrames`, not a bare array. Do not
"simplify" it back — the second field is evidence that exists nowhere else in the recording.

## 2026-08 · D-075 · Video playback = PyAV; FFmpeg ships via pip — supersedes D-002, D-013, D-015, D-017

**Context:** D-002 chose libmpv for playback and D-011/D-013 built the consequences: a startup
probe, a guided per-OS install dialog, and a lazy `import mpv`. The cost lands entirely on the pip
channel, where the user must install libmpv *and* FFmpeg by hand — on Windows by downloading an
`mpv-dev` archive off SourceForge and setting `AVIALSYNC_MEDIA_ROOT`, because no Windows package
manager ships `libmpv-2.dll`. That is the project's worst install story and it gates the platform
most labs actually run.

**Decision:** replace libmpv with PyAV (`av` on PyPI, FFmpeg bundled inside the wheel) for playback
and probing, and deliver the remaining `ffmpeg`/`ffprobe` executables through a pip-installed wheel
rather than an OS package. `pip install avialsync` then requires no OS-level step on any platform.
Execution plan, step status, and traps live in **MIGRATION_PYAV.md**.

**Evidence** (macOS arm64, three 1440×1080 files, 3-cam fanout, long-GOP worst case, against the
BLUEPRINT.md ≤ 250 ms scrub budget):

| Interaction | libmpv | PyAV + frame cache |
|---|---|---|
| Jump to a new time | 330 ms — over budget | 106 ms |
| Drag the slider | 338 ms — over budget | 8 ms |
| Re-scrub a covered span | 333 ms — over budget | 7 ms |

libmpv costs ~330 ms whether it jumps, drags, or revisits ground it just covered. The flatness is
the finding: that is the exact-seek settle round-trip through the `seeking` property observer, not
decode work, and it cannot improve on a re-scrub because mpv holds no memory of where it just was.
Sustained decode measured 1679 fps aggregate across three concurrent panes against ~180 fps needed
to feed them — PyAV releases the GIL, so hardware decode is not required to meet the budget.

**This also removes a correctness hazard.** Today libmpv decides which frame to *display* while the
ffprobe pts table decides which frame the readout *names*; `_frame_tolerance`,
`_maybe_finish_seek`, and the `_PTS_EPSILON_S` note in `ui/video_timing.py` all exist to reconcile
two authorities, and that note records a real shipped bug where the readout named the wrong frame
and a forward step did nothing. After this change one call — `frame_index_at` — both selects and
names the frame, so they cannot disagree. **Do not reintroduce a second authority.**

**Binding invariant:** the frame shown for master time `t` is the frame whose presentation interval
contains `t`, i.e. the last frame with `pts <= t`. A reader returning the *first frame with
`pts >= t`* is wrong at every scrub position between two frames — measured at 179/179 mid-interval
probes on CFR and VFR alike, a 33 ms misattribution at 30 fps. Caches are keyed by integer frame
index, never by float time. `tests/test_frame_identity.py` enforces this with footage whose every
frame encodes its own index in its pixels.

**Alternatives rejected:** Qt Multimedia — already free in the PySide6 wheel, but `setPosition` is
not frame-exact, which is the application's entire premise. python-vlc — same native-dependency
problem as mpv with worse seek accuracy. OpenCV — pip-installable but unreliable on B-frame
content; `napari-pyav` exists precisely because OpenCV's seeking glitched. Publishing our own
libmpv wheels — viable, and the only option that changes no application code, but it leaves the
project maintaining three-platform native build CI forever to keep a component that is slower than
the alternative at the job we need.

**Consequences:** D-013's probe-and-guide dialog and D-015's bundled-libmpv rule lose their
subject; D-017's `python-mpv` pin is dropped. `import mpv` disappears from the codebase. The
per-OS render split in `ui/video_pane.py` collapses to one path, and `engine/player.py`'s drift
correction is deleted outright — the app becomes the clock rather than chasing one. The CI libmpv
fetch, its SHA-256 pin, and the `import mpv` probe go with them.

`packaging/fetch_media_libs.py` is **deleted**, along with all media staging, the
`AVIALSYNC_MEDIA_ROOT` handling in the PyInstaller spec, the conda recipe's `ffmpeg` dependency, and
`runtime.py`'s whole executable search. Proxy generation, clip export, and the demo generator were
ported to PyAV rather than given a bundled-FFmpeg wheel — **no candidate wheel met the stated
criteria** (both binaries, inside the wheel, all three platforms): `imageio-ffmpeg` has no
`ffprobe`; `static-ffmpeg`, `local-ffmpeg`, and `portable-ffmpeg` download on first use, which
D-014 rejects; `ffmpeg-binaries` has no Linux aarch64 wheel and a 0-byte `any` fallback; and
`shaka-streamer-binaries` drags in an unrelated packager. Porting needs no new dependency at all
and covers every platform PyAV supports. See MIGRATION_PYAV.md step 7.

`tools/make_fixtures.py` still shells out to `ffmpeg`, deliberately: it is a build-time fixture
generator, not part of the application, and CI installs `ffmpeg` for it alone.

**Licensing — CLOSED by D-076.**

Confirmed by inspection of the installed wheel (`av` 18.0.0, macOS arm64): its bundled `.dylibs`
include `libx264.165.dylib` and `libx265.216.dylib`, and `av.codec.Codec("libx264", "w")` resolves,
so the shipped FFmpeg is GPL-configured rather than merely capable of being built that way.

That was an open question only because D-069 kept a commercial licence alive, which GPL components
would have foreclosed. **D-076 drops the commercial licence**, so there is nothing left to
foreclose: GPL-2.0-or-later is compatible with AGPL-3.0-or-later, the stock wheels are used as
published, and the project takes on no wheel-building burden. `docs/licensing.md` states this
plainly.

Note also that AGENTS.md's "no GPL/AGPL dependency" line predates D-069 and is stale; it is
corrected in this change.

**One caveat survives and must stay documented:** on Linux, PySide6 needs system graphics libraries
(`libgl1`, `libxkbcommon`, xcb). Normal desktops have them; bare containers do not. That is Qt's
floor, was equally true before this change, and no packaging decision removes it. `docs/install.md`
states it plainly rather than omitting it.

## 2026-08 · D-076 · AGPL-3.0-or-later, single licence; the CLA is dropped — amends D-069, D-015, closes D-075's open licensing question

**Context:** D-069 made the project AGPL-3.0-or-later *and* kept a commercial licence available
from the copyright holder, which required a CLA granting sublicensing rights on every contribution.
That option was never exercised, and keeping it alive had running costs paid in three places: every
contributor had to accept a CLA before their first patch, every dependency decision had to be
checked against a licence nobody was using, and the PyAV migration ran straight into it — the stock
`av` wheels bundle libx264/libx265, so adopting them at all was blocked behind a licensing question
that existed only because of the commercial option (D-075).

**Decision:** AvialSync is **AGPL-3.0-or-later and nothing else**. There is no commercial licence,
no dual licensing, and no CLA. Contributions are accepted under the project's own licence, the way
most open-source projects work.

**Consequences, in the order they bite:**

- `CLA.md` is deleted. Contributing needs no agreement and no acknowledgement line in a pull
  request. `CONTRIBUTING.md`, `README.md`, `AGENTS.md`, and `ARCHITECTURE.md` drop every mention.
- **This is a one-way door, and that is accepted deliberately.** Once outside contributions land
  without a CLA, the project cannot relicense — including reinstating a commercial option — without
  the agreement of every contributor. Copyright is no longer consolidated in one person. Anyone
  reading this later and wanting to change the licence must find and ask every author.
- **D-075's open licensing question is closed.** The GPL-configured FFmpeg inside the PyAV wheel
  (libx264/libx265, confirmed by inspection) is licence-compatible with AGPL-3.0-or-later and there
  is no longer anything for it to foreclose. Use the stock wheels; no LGPL-configured build is
  needed, and no wheel-building burden is taken on.
- **D-015's LGPL preference is retired as a licence matter.** LGPL builds are still fine to prefer
  for redistribution simplicity, but a GPL-configured dependency no longer requires escalation. The
  rule that survives is the plain one: name the licence of any new dependency in the PR and check it
  is compatible with AGPL-3.0-or-later. PyQt stays banned, now purely because its commercial-or-GPL
  terms are worse for downstream users than PySide6's LGPL.
- Versions 0.1.0b1 through 0.1.0b5 remain Apache-2.0 permanently, exactly as D-069 recorded.
  Relicensing is forward-only in both directions.
- The plugin boundary is unchanged: a plugin written against the published `TimeSeriesSource`,
  `VideoSource`, or `SessionSource` interfaces is a separate work whose author picks its licence.
  Labs must be able to keep a loader for a proprietary instrument format closed.

**Alternatives rejected:** keeping the CLA purely to preserve future licence flexibility — it
carries real contributor friction for an option that has gone unused, and holding it "just in case"
is how the licensing question ended up blocking a decoder migration.

## 2026-08 · D-077 · The video grid holds overlay state for panes that do not exist yet

**Context:** On a three-camera AOL session only the first camera showed its 2D pose overlay. The
tracking CSVs were present, the manifest bound each one to the right camera, and every one of them
imported successfully — the routing tests in `tests/test_aol_pose_routing.py` passed throughout,
because they only ever checked the manifest and `MainWindow._overlay_sources`.

The loss was one line further on. `VideoGrid.set_overlay_tracks` resolved a path to a pane with
`self._paths.index(path)` and returned silently on `ValueError`, and nothing ever re-offered the
tracks. That return is reached constantly, because the two pipelines run at different speeds:

- A pane is built only after the previous pane's decoder has opened (D-040), and opening one
  demuxes the entire file to build its presentation-timestamp table.
- The pose CSVs import concurrently beside that, off a queue of their own.

So camera 1's pane exists within milliseconds and cameras 2 and 3 are still minutes of demuxing
away when their overlays resolve. Every camera after the first had its overlay computed correctly,
delivered to a grid that had nowhere to put it, and dropped. The symptom looks like a loader or
camera-matching bug and is neither.

**Decision:** `VideoGrid` retains the last overlay tracks requested for each path, and the
broadcast tracking readers, and applies them in `add_pane`. Arrival order between a pane and its
data is not something a caller should have to reason about; the grid is the one object that knows
both, so it is the one that reconciles them.

Do not "simplify" this back to a direct lookup. The direct form is not a faster version of this —
it is a version that works only when the data happens to lose the race, which on a single-camera
session it always does, which is why this survived the test suite.

**Alternatives rejected:** re-calling `MainWindow._refresh_overlays` from `create_video_pane` —
it fixes the same case, but leaves the hazard in place for every future caller of
`set_overlay_tracks` and puts knowledge of overlay routing back into the video path. Waiting for
all panes before importing pose data — it serialises two pipelines that are independent, on the
slowest step in the load.

**Consequences:** the held tracks own `MappedChannelReader`s over mmap'd pyramids, so `remove_pane`
drops them and `MainWindow._on_video_remove_requested` drops the matching `_overlay_sources` entry.
A camera the user removed is not coming back on its own.

## 2026-08 · D-078 · A message the rig recorded is evidence, not an annotation

**Context:** experimentalists write prose into their recordings. Open Ephys' `MessageCenter` is an
event stream whose labels are free text typed during acquisition; other formats carry a commented
header or a note appended when the session stopped. AvialSync read none of it. `NeoLoader`
explicitly skipped non-numeric event channels — correctly, since a text label has no logic level to
plot — and the text went with them.

The obvious place to put the recovered text was `AnnotationStore`: it already holds timestamped
labels, already draws them on the overview, already exports CSV.

**Decision:** messages get their own store, their own panel, and their own lane. `core/messages.py`
defines the record; `TimeSeriesSource.messages()` is an additive optional hook beside
`exact_time_mapping()`; `ui/message_panel.py` holds `MessageStore` and the read-only `MessagePanel`,
which is the Inspector's third tab, between Values and Annotations.

An annotation is authored by the user, edited in place, and exported as their own work. A message
belongs to the source file and cannot be written back to it. Sharing one store would have made a
data record silently editable in a table cell, and would have mixed the two provenances in the
annotation CSV export — an exported row would no longer say whether a human or a rig wrote it.
Two stores that never merge is the cheaper property to hold than a provenance field every consumer
must remember to check.

**A message with no time stays untimed.** The panel shows those as a block above the table and the
overview lane omits them entirely. Serialising `None` as `0.0` would put a file header at the first
sample and make it read as a description of it; that is fabricated evidence, in the one place a
user goes to read what actually happened.

**Times are stored in source time and mapped on read.** `MessageStore` keeps each source's raw
times and its `TimeMap`, exactly as channel data is remapped rather than re-imported, so correcting
an offset moves a note and the trace it describes together.

**Alternatives rejected:** a `Marker` subtype with a `read_only` flag — one forgotten check makes a
data record editable, and the export still has to branch. Harvesting messages only on an
`events: True` import — a signals-only import would then silently lose the notes describing it.
Deduplicating identical notes inside `NeoLoader` — a session fans one recording into several
streams and each import legitimately reports what its file contains; the duplication is only
observable where the streams meet, so `MessageStore` collapses it there.

**Consequences:** messages ride in `SourceInspection`, because that is what already survives into
the sidecar manifest and reaches the UI intact on a cache hit, when the loader is never opened.
`_IMPORT_CACHE_VERSION` is deliberately *not* bumped: no cached array changes meaning, a manifest
without a `messages` key simply has none, and bumping would force a multi-gigabyte re-import of
every source on disk to gain a text field. A recording imported before this shows its messages
after one re-import. A loader that raises from `messages()` loses its prose and keeps its import —
losing samples fails an import, losing a comment must not.

## 2026-08 · D-079 · Colour literals live in `ui/theme.py` and nowhere else

**Context:** custom-painted widgets need colours Qt's palette has no role for — "this is a defect",
"this lane is not that lane", "marker 3 is not marker 4". Every one of them had been solved with a
hex literal at the point of use: the Data-gaps lane, the four status severities, the A/B loop pins,
the warning badges, the channel-tree border, and the seven-colour annotation cycle.

Two failures follow, and both had already shipped. A literal tuned against one surface is wrong on
the other — the readout's `#777` sample index was near-invisible on a dark panel, and the amber
`#f0c674` status read as dark grey on a light one. And a literal ignores the platform accent
entirely, so an application that otherwise follows the user's accent, contrast and font quietly
stopped following it the moment a widget painted itself.

**Decision:** `ui/theme.py` is the only module allowed to contain a colour literal, and what it
contains is *hues*, not finished colours. `on_surface(palette, hue)` solves saturation and lightness
against the live surface on every call, so one constant renders as a pale mark on a dark panel and a
deep one on a white panel. `evidence_color`, `status_color`, `marker_color` and `loop_pin_color`
name a *meaning*; the palette decides what that looks like.

The literals that remain in `theme.py` are the Dark and Light palette definitions and the macOS
accent table. Those are the theme stating its own surfaces, which is the one place a colour is not
derived from anything.

**A stylesheet is a literal the moment it is set.** Qt re-resolves palette *roles* on an appearance
change but never re-runs the f-string that produced a stylesheet, which is why every
`setStyleSheet("color: #…")` froze at whichever theme was current when its widget was built.
`follow_palette(widget, build)` re-applies the builder on `QEvent.PaletteChange`. Prefer
`setForegroundRole` where a role suffices — it needs no helper at all. A self-painting widget must
also request its own repaint on `PaletteChange`; Qt only does that for widgets it styles itself,
which is why `TimelineOverview` grew a `changeEvent`.

**Alternatives rejected:** a fixed "semantic palette" of dark and light variants — two literals per
meaning instead of one, and still blind to the accent. Deriving *every* colour from the accent —
a categorical sequence must stay evenly spread to do its job, and collapsing it toward the accent
destroys the only property it has. Leaving marker colours alone as "identity, not theme" — they are
identity, but identity that was unreadable on half the themes.

**Consequences:** `Marker.color` is now a property resolving `color_index` against the live palette,
so a marker created under one appearance is legible under the other; nothing persists a marker
colour, so no session file changes. Hue separation is enforced rather than assumed: a cyan accent
rotates the Messages hue straight onto the defect red, so `_separated` pushes it clear. `hueF()`
answers -1 for an achromatic colour and macOS Graphite is very nearly that, so `accent_hue`
substitutes a stable hue rather than deriving every lane from -1 and painting them all alike.
Marker saturation is 0.8 because at the lane saturation the closest of the seven differed by 0.14 in
RGB, under the 0.15 two colours need — measured, not chosen. Tests assert these properties and never
a hex; a test that pins a literal is the same bug, and one that pinned `#f0c674` is what let the
frozen amber sit unnoticed.

## 2026-08 · D-080 · AOL extracted-metric MAT files are detected by filename, not a fixed folder

### Context

`docs/formats/avialsync_data_schema.md` documents a separate optical-flow/motion-index extraction toolbox that
externalizes each `(ROI, metric)` result as a plain single-variable `-v6` MAT file —
`<roi_id>__<metric>.mat`, holding `roi_metric_data`, no time column, no header — under a
`data_root` folder placed next to that toolbox's own primary `.mat` (the `-v7.3` `Analysis_Set`
object graph, which needs MATLAB and is explicitly out of scope). The schema is explicit that the
`data_root` folder's *name* is not fixed: it defaults to `<export_filename stem>_data/` but follows
whatever `export_filename` a lab configured, and nothing constrains how deep it sits relative to an
AOL session folder.

### Decision

`AOLManifest.metric_files` (populated by `_collect_extracted_metrics`) does not look for a fixed folder
name. It walks the whole AOL session folder (`session_dir.rglob("*.mat")`) and matches each
candidate against `ROI_METRIC_FILENAME_RE` (`^(\d+)__(.+)\.mat$`, `aol_metric_loader.py`) — the
same contract `parse_roi_data_filename.m` encodes. `thumbnail.mat` never matches, since it carries
no `roi_id` prefix, which is what keeps the one per-camera reference frame out of this path without
a special case.

The immediate parent folder (`video_type` in the schema) is resolved back to one of AOL's own
camera labels with the same longest-match, longest-first rule `_collect_2d_tracks` already uses for
2D pose files, because the toolbox's own sanitization (`[^A-Za-z0-9_.-]` → `_`) can turn a camera
name's punctuation into underscores. A folder matching no known camera is still collected under its
own raw name — a `data_root` dropped without its sibling videos still loads, just without epoch
alignment (`start_epoch` stays `0.0`).

Timing reuses the exact per-camera axis the videos and EKS tracking already sit on: the timing-file
parse loop that fills `video_start_epochs` now also fills `camera_start_epochs` (keyed by camera
label, since a metric file has no video path of its own to match against), and `_metric_items`
rebases through the same `_rebased()` anchor-epoch step `_video_items`/`_eks_items` use. No new
timestamp-reconstruction path was added.

Unlike pose data (D-046), an extracted metric is an ordinary recorded signal: `_metric_items` sets
no `role`, so it reaches `plot_pane.load_channels` exactly like the encoder trace — this is the
point of the feature, since these traces are meant to be inspected like any other sensor.

### Alternatives rejected

A hardcoded `data_root`-suffixed folder name — breaks the moment a lab renames `export_filename`,
which the schema explicitly allows. Requiring the folder to sit at a fixed depth under the session
— the schema's own §2 layout note says extra nesting is normal and only basenames matter.

### Consequences

`tests/test_aol_metric_routing.py` covers detection under an arbitrarily named, arbitrarily nested
`data_root`, camera-epoch alignment against the sibling video, and the unmatched-camera fallback.
`tests/test_aol_metric_loader.py` covers the loader itself: built-in metric column mapping (§3),
the generic fallback for a custom metric or a column-count mismatch (never mislabeling a column
rather than guessing), and `thumbnail.mat` exclusion. Adds `scipy` (BSD-3-Clause) as a runtime
dependency — the first and only reader of `-v6` MAT files in this codebase; the primary `-v7.3`
`Analysis_Set` file remains unreadable by design (§1 of the schema) and no code here attempts it.

**Amended by D-081:** the toolbox's own measured schema later showed this per-ROI store is the exporter's *upstream* store, not its integration surface, and that the preferred per-camera export is itself v7.3/HDF5. The detection rule above still governs the per-ROI store; `h5py` now reads the export beside it.

## 2026-08 · D-081 · The video-extraction export is the ROI-metric surface, and it is HDF5

### Context

D-080 read the video-extraction toolbox's upstream per-``(ROI, metric)`` store: plain v6 MAT
files named ``<roi_id>__<metric>.mat``, one array each, no time axis. The toolbox's measured
output schema shows that store is not the integration surface. The toolbox *exports* one file
per camera into the acquisition tree --
``<recording>/video-extraction/<variant>/<Camera>.mat`` plus ``<Camera>.metadata.json`` -- and
that export carries what the per-ROI store cannot: the time axis, the ROI labels, the ROI
geometry, and the provenance of its own column names.

### Decision

`AOLVideoExtractionLoader` reads the export and is preferred over the per-ROI store; an export
supersedes that store for its camera in `build_manifest`, since both hold the same numbers and
importing both would plot every ROI twice, once on real timestamps and once on synthesised ones.
`AOLMetricLoader` stays for cameras with no export, and gains support for the optional
`roi_metric_columns` variable the schema documents on newer per-ROI files.

Four properties of the format drive the implementation, and each is a way to get it silently
wrong rather than an error:

- **MAT v7.3 is HDF5**, so `h5py` reads it and `scipy.io.loadmat` cannot. Both loaders exist
  because the two stores are genuinely different formats, not because of duplication.
- **The JSON sidecar is required.** MATLAB writes cell/char arrays as HDF5 object references to
  `uint16` arrays; every label pulled from the `.mat` would need dereferencing and
  character-decoding, while the sidecar carries the same values as plain types. It is also what
  detection matches on, so a MATLAB file from another tool in the same tree is never claimed.
- **h5py reports MATLAB's shapes reversed**: `metrics/<metric>` is `(n_roi, n_col, n_frames)`.
  Fixtures are written in that order deliberately -- written the MATLAB way round, they would
  pass against a loader that indexes the data wrongly.
- **The first `MI` sample is NaN in every file**, because a frame-difference metric has no
  predecessor at frame 1. It is preserved; dropping it shifts the channel one frame against
  every other source in the session.

**The time-axis correction is resolved in the loader, not at scan time.** The file may carry an
absolute POSIX axis or a recording-relative one, and only whatever opened the HDF5 knows which.
An AOL session's master axis is seconds since midnight (D-045), so absolute times need the
anchor epoch subtracted while relative times need the camera's already-rebased start added. The
session hands over both reference points (`anchor_epoch`, `start_epoch`) and the loader picks;
deciding at scan time would mean opening every HDF5 file just to choose, or guessing.

**Channel names are `{roi}_{column}`, not the schema's suggested `{roi}/{column}`.** A channel
name becomes a cache filename verbatim -- `PyramidBuilder` writes
`cache_dir / f"{channel_id}_t.npy"` with no sanitisation -- so a slash would be a path separator
on POSIX and rejected outright on Windows. Collisions are real from two directions: ROI labels
are user-entered and not unique within a camera, and `motion_index` and `flow_kinematics` both
emit an `MI` column. The metric is inserted first because it keeps the name readable, and the
ROI id is the fallback that cannot collide.

Like the per-ROI store and unlike the pose outputs beside them, these are ordinary recorded
signals: no `role`, so they reach plot rows (D-046).

### Alternatives rejected

Reading labels out of the HDF5 to make the sidecar optional -- it is written whenever the `.mat`
is, so the decoding work buys nothing. Trusting `metric_column_source` silently: `table` and
`mismatch` mean the labels were inferred now rather than recorded, which is logged rather than
presented as fact. Importing both stores and de-duplicating later -- the duplication is
observable as doubled plot rows long before anything could collapse it.

### Consequences

`tests/test_aol_video_extraction_loader.py` covers axis order, the NaN, both time-base
corrections, filename-safe names, both collision paths, determinism, and the malformed cases
(ragged cell, frame-count disagreement, backwards time, missing sidecar). A ragged metric --
h5py `dtype == object`, which no measured file had -- is declined rather than indexed on a
guess. `tests/test_aol_video_extraction_routing.py` covers the supersede rule and that a foreign
`.mat` is not claimed. Adds `h5py` (BSD-3-Clause) as a runtime dependency.


## 2026-08 · D-082 · A skeleton is detected from geometry when the data declares none

### Context

D-041 refused to infer skeleton edges, and D-046 reaffirmed it: point names do not imply
anatomy, and a viewer that reads `head_bar` and draws a bone to `left_shoulder` has invented
scientific semantics the recording never carried. That refusal was right about *names* and was
read as a refusal to derive topology at all.

The practical result was a 3D view with no bones on most data. `trial_config.yml` is the only
source of topology AvialSync had, so an AOL session without a `skeleton:` block, a folder loaded
outside a session, and every non-AOL pose format all rendered as a cloud of unconnected markers
— which is what a reader has the hardest time reading a pose out of.

### Decision

Topology may be derived from the **trajectories**, never from the names.

`core/skeleton.py` measures the distance between every pair of points across a strided sample of
the recording, and keeps a pair only when that distance holds steady — a length coefficient of
variation at or below 0.15. A minimum spanning tree over those rigidity costs is the skeleton;
pairs with no rigid evidence are dropped rather than linked, so the result is a forest and two
animals in one arena stay two animals. Each component is rooted at its topmost point along the
view's anatomical vertical (D-046), which gives every edge a direction: the estimate is emitted
parent-first, breadth-first from the root.

Precedence is fixed, in three steps. A skeleton declared in `trial_config.yml` wins. Failing
that, an AOL session falls back to the rig's own chain — `left_toe` up the forelimb to
`head_bar` and down the other side, `DEFAULT_SKELETON_CHAIN` in `aol_session_loader.py` — built
only from the parts that session's EKS export actually contains, so a rig without `left_elbow`
joins `left_paw` straight to `left_shoulder` instead of losing that limb to two dropped edges,
and a rig the chain does not recognise (fewer than two members present) produces nothing.
Geometry detection fills the gap only when neither declared anything. A derived skeleton is drawn **dashed** and tapering away from its root,
and the pane's status line says `detected` rather than `from session`, so a reader is never shown
AvialSync's reading of the geometry as if it were the recording's own claim. A `Bones:` selector
pins `Auto`, `Detected`, or `Off` against later loads.

Declared edges are also now resolved against the point names actually loaded — exact, then
case-insensitive, then one unambiguous suffix (`head_bar` for `ensemble_head_bar`). This renames
endpoints of edges the data already declared; it never creates one, and a name matching two
points is dropped rather than picked between.

### Alternatives rejected

Inferring from names, still (D-041 stands: this module never reads a name). Correlation of
velocities rather than distance rigidity — it links a whole animal to itself, since every marker
on one body moves together. Forcing one spanning tree over all points, which draws a bone between
two unrelated bodies whenever nothing better is available. Running detection across sources,
which compares points from caches that share no timestamp array. Drawing derived bones like
declared ones, which is the actual thing D-041 was protecting against.

### Consequences

Detection runs once per pose import, on the UI thread, bounded to 64 points and a 400 k-element
pairwise pass (256 frames at 27 points, 97 at 64). Measured 11.5 ms at the 64-point worst case
against the 30 ms UI-callback ceiling; `tests/benchmarks/test_bench_tracking_3d.py` guards it at
25 ms, and the 2 ms cursor budget is untouched because nothing here runs per tick. Changing the
vertical axis re-roots the estimate from the samples cached at load, rather than re-reading.

The rig default reaches `AOLEksLoader` as its `skeleton` config, which is what strips model
prefixes off channel names. An AOL session with prefixed EKS columns and no declared skeleton
therefore names its channels `head_bar_x` where it previously named them
`ensemble_head_bar_x` — a one-time sidecar cache rebuild for those sessions, and the reason the
names now match the bones drawn over them.

`_read_trial_config` now parses a YAML sequence as a list. It folded one into a mapping, so a
skeleton that branches — `head_bar` parenting both shoulders — kept only the last of those edges
and silently lost the rest. `apply_session_layout` sets the skeleton unconditionally, including
to nothing, so a session that declares none no longer inherits the previous session's bones.

`tests/test_core_skeleton.py` covers recovery of a rigid chain, rooting and its inversion, the
forest, gaps excluded pair-by-pair, and that anatomical names on unrelated trajectories still
produce nothing. `tests/test_ui_tracking_3d.py` covers precedence, name resolution, ambiguity,
the modes, and re-rooting; `tests/test_aol_pose_routing.py` covers the branching skeleton and
both session paths.

## 2026-08 · D-083 · Video-derived data is timed from the camera start, and shares one lane

### Context

D-081 had `AOLVideoExtractionLoader` prefer the export's `absolute_times`, on the schema's own
advice that it is "the one to use for cross-source alignment" because it comes from the camera's
hardware timestamp log rather than from `sampling_rate x index`. That reasoning is right about
*spacing* and wrong about *origin*.

Measured on the reference session (`2026-05-08/experiment_1/09-35-24`):

| source | frame 1 |
|---|---|
| `FaceCam-relative times.txt` line 1 | `08-05-2026;09:35:26.3120` -> master `34526.312` |
| `video-extraction/default/FaceCam.mat` `absolute_times[0]` | `1778229326.312` = `08:35:26.312` UTC |

Exactly 3600.000 s apart. The camera writes a local wall clock; the MATLAB exporter converted it
to true POSIX, and an AOL session's master axis is that same wall clock read as seconds since
midnight (D-045) — the encoder log, the timing files, and every folder name in the tree are on
it. So the two are the same instant written two ways, one recording site's UTC offset apart, and
rebasing the absolute axis put every ROI metric a full hour before the video it was extracted
from: a session spanning 08:35:26 to 09:36:26 instead of 60 s.

The strip below it had a second problem of its own. One recording emitted eleven Data Streams
lanes, seven of them pose and ROI-metric files extracted from the same three videos and therefore
covering the same span, above the one encoder lane whose span actually differs.

### Decision

1. Inside a session the **camera start wins**. `_video_extraction_items` passes
   `time_base="camera_start"` whenever the manifest resolved a start for that camera, and the
   loader then places frame 1 there and keeps the file's own frame-to-frame spacing.
   `timestamps` and the camera's `*-relative times.txt` are the same numbers from the same
   hardware log — 60.187474 s against 60187.474 ms on the measured file — so this keeps every
   claim D-081 made about spacing while taking the origin from the one reference both sides
   already agree on, with no time zone in the arithmetic.
2. The loader keeps **both** axes and chooses between them; `absolute_times` remains what a file
   opened outside a session is timed by, since there is then no camera start to anchor to. Where
   the two disagree by more than 50 ms the residual is logged rather than silently absorbed, so a
   genuine desync is still visible behind the correction for a time zone.
3. `SessionItem.coverage_group` names a shared Data Streams lane. Sources naming the same group
   draw as one lane spanning all of them, positioned at the first member. AOL groups its 3D pose,
   per-camera 2D pose, and ROI-metric exports as `"Video tracking"`; the cameras keep their own
   lanes, because that a camera is present is not the same statement as that it was tracked.

   It is a `SessionItem` field and not a `config` key for the reason `label` is not: config is
   hashed into the sidecar cache key, so naming a lane would rebuild every pyramid under it.
   Only a session knows which of its files cover one span — nothing about the files says so.

### Consequences

The reference session's ROI metrics now cover master `[34526.312 .. 34586.499]` against the
video's `[34526.312 .. 34586.502]`, and the strip shows five lanes where it showed eleven.

`time_base` *is* a config key, so it is in the cache key: the video-extraction sidecar caches of
any session already imported are rebuilt once, which is correct, because the timestamps they hold
are the wrong ones. The pose caches are untouched — grouping is what would have invalidated them,
and grouping stays out of config.

A `.avv` restored in a later run has no session layout to read groups from, so its lanes are
per-source until the folder is dropped again. Persisting them means a session-file field, which
is not worth a format change for a lane label.

Scrolling the row stack needed a `QScrollArea` around the graphics view: pyqtgraph re-pins its
scene rect to the viewport on every resize, so the `ScrollBarAsNeeded` the pane used to set on the
view itself could never acquire a range, and rows past the bottom edge were clipped rather than
reachable. `_apply_stack_height` gives the view the height its visible rows need; while they fit,
the stack stays viewport-high and nothing about the old behaviour changes.

Measuring that turned up a defect underneath it: `plot_pane` timed its 8 ms row-build slice with
`time.monotonic`, which on Windows is `GetTickCount64` at a measured 15.625 ms resolution. A whole
128-row requery could finish inside one tick, read as 0 ms, and never yield — the budget protecting
UI responsiveness did nothing on Windows, and `test_ui_plot_sliced_refresh` flaked at 7/40 because
of it. Every budget in that module now uses `time.perf_counter`; the same 40-trial probe reports
1/40, and `test_bench_row_build_slice` falls from a 18.5 ms mean / 82.0 ms max to 9.9 ms / 21.4 ms â€”
the worst UI block during a large load, which is what D-060 sliced the work to bound in the first
place. `test_bench_window_duration_change[128]` rises 19.9 -> 21.8 ms (+9.5%, ceiling 30 ms), which
is the cost of a callback that now really does yield; `[32]` is unchanged. AGENTS.md carries the
trap. The tests that fake this clock patch `plot_pane._elapsed` rather than reassigning
`time.monotonic` process-wide for the duration of a loop.

`tests/test_aol_video_extraction_loader.py` covers the hour-out case, an export carrying only an
absolute axis, and the disagreement log line; `tests/test_aol_video_extraction_routing.py` covers
`time_base` present with a camera start and absent without one, and the grouping;
`tests/test_transport_layout.py` covers the merged lane and the removal of one member.

## 2026-08 · D-084 · A seek is answered by its own frame, not by any frame

### Context

`VideoPane.is_seeking` was a bare boolean: `seek()` set it and `_on_frame_ready` cleared it,
whichever frame that happened to be. `Seeker.is_settled()` is documented as "every pane has painted
the frame it was asked for", and it cannot know that from a boolean.

Opening a pane makes the gap reachable rather than theoretical. `_on_opened` issues a seek of its
own so something is on screen, so a pane that has just reported `has_media` still has a decode in
flight. Delaying only that first decode makes the failure deterministic:

```
after has_media:    is_seeking=True  time_pos=0.0     <- open-time seek still outstanding
after seek(20.25):  is_seeking=True
waitUntil returned: time_pos=0.0  frames delivered=[(0, 0.0)]
```

The caller waited for `not is_seeking`, was released by the *open-time* frame, and read the frame
before the one it asked for. `test_the_pane_reports_the_frames_own_timestamp_not_the_request` had
been failing intermittently in full-suite runs for exactly this reason — under load the open-time
frame is more likely to land after the next `seek()` call, which is what made it look like a slow
test rather than the product defect it was. `tests/test_sync_golden.py` never saw it because it
additionally checks `abs(pane.time_pos - expected_time) <= tolerance`; that guard was compensating
for this defect.

### Decision

Every seek carries a request id. `VideoPane.seek` increments `_seek_id` and passes it to
`DecodeWorker.request(request_id, source_time)`; the id travels *with* the time in `_pending`, so a
coalesced request keeps the id of the time that survived rather than being reported under a newer
id. `frame_ready(request_id, index, pts, rgb)` echoes it, and `_on_frame_ready` clears `is_seeking`
only when `request_id == self._seek_id`.

Every frame is still painted and still updates `time_pos`. The decoder emits in decode order on one
thread, so anything arriving is newer than what is on screen; withholding it would show a staler
frame, not a safer one. Only the *flag* is gated.

Do not reduce this to a boolean again, and do not "simplify" `_pending` into parallel id and time
fields — the pairing is what makes coalescing keep a truthful id.

### Consequences

`Seeker.is_settled()` now means what it says, so anything gating on a completed seek — scrub
release, snapshot and clip export, the readout — acts on the frame it asked for. The intermittent
failure is gone: `test_an_open_time_frame_does_not_answer_a_later_seek` reproduces the old
behaviour deterministically by delaying the first decode, and fails on a tree with the fix reverted.

No measurable cost: `test_bench_pyav_jump_to_a_new_time` and the coalescing benchmarks are
unchanged, an integer being all that was added to a request. The golden sync tests are untouched
and passing, as a change in seek logic requires.


## 2026-08 · D-085 · A comment field must never cost the recording

**Context:** D-078 established that a rig's prose is the least load-bearing thing a file carries —
"losing samples fails an import, losing a comment must not." The Open Ephys path did the opposite.
neo's `OpenEphysBinaryRawIO` validates *every* event stream while parsing the whole recording's
header, so one malformed annotation folder raises before any continuous stream is reached.
Reproduced against neo 0.14.5: a `text.npy` written as `"U"` instead of `"S"` raises
`AttributeError: 'numpy.str_' object has no attribute 'decode'`, and a MessageCenter folder declared
in `structure.oebin` with no `.npy` files raises `AssertionError: Event stream does not have
timestamps!`.

Neither is what the user saw. `neo.io.get_io` selects a reader by sniffing extensions, so a path it
cannot parse does not fail — it comes back bound to whichever unrelated format also claims `.npy`
or `.txt`. For an Open Ephys recording that was **ElphyIO**, and its complaint,
`NeoReadWriteError: This IO does not support lazy reading`, named neither Open Ephys, nor
MessageCenter, nor text.

A third defect had no error at all. `_neo_streams` guards neo behind `except Exception` and returns
`[]`, so a folder holding one bad recording beside three good ones scanned "successfully" with the
bad one's streams simply absent — a session that looks complete while missing data.

And neo decides **once per recording** whether event timestamps are seconds or sample numbers:
`_use_direct_evt_timestamps` is a scalar assigned inside a loop over event streams, so the last one
read wins and `_rescale_event_timestamp` then applies it to all of them. Measured: deleting
`sample_numbers.npy` from the annotation folder moved the *TTL* channel from 5.5 s to 0.0055 s.

**Decision:** four changes, one principle — a defect in prose costs the prose, and nothing else.

**Open Ephys event prose is read by `open_ephys_format`, not taken from neo.** `read_messages()`
decides the seconds-or-sample-numbers rule *per stream*, from the file present in that folder, so
two streams may legitimately disagree. It also decodes `"U"` and `"S"` alike, which means the text
survives a file neo cannot read at all. `NeoLoader.messages()` prefers it and falls back to neo's
event labels for every other format; `None` from `_recording_messages()` means "not handled here",
which is not the same answer as an empty list.

**A recording is checked before neo opens it.** `event_stream_defects()` reports only what is fatal
to the whole recording — a declared-but-absent folder, which neo warns about and skips, is
deliberately not a defect. `NeoLoader` raises `SourceOpenError` naming the folder and the problem.
This is the one place the generic neo adapter knows a format by name, and it is worth it: every
other format neo reads fails on the stream that is actually broken and needs no pre-flight.

**`get_io`'s probe exception is kept.** It is the true cause; the substituted reader's error is
noise from an unrelated format. `_open_failure()` leads with the first and labels the second.

**A scan that leaves something out says so.** `SessionLayout.warnings` carries it to the drop
controller, which shows it on the transport status line. A scanner still must not fail a whole
folder because one recording in it is unreadable — but dropping it silently is worse than either.

**Consequences:** the message panel filters by hiding rows rather than rebuilding them. Rebuilding
measured 51–87 ms per keystroke at `MAX_MESSAGES`, two to three times the 30 ms an interaction may
hold the UI thread (AGENTS §3); hiding measures 10–13 ms. The first build after an import still
costs ~54 ms, which is a one-off on a store change rather than per keystroke, and is left alone
rather than paid for with a model/view rewrite of a working panel. `test_filter_narrows_the_table`
now asserts which rows are *visible* instead of `rowCount()` — the property it exists to protect,
and the stronger assertion of the two.

**The original `.continuous` format is read too.** neo does not implement its `messages.events` at
all — `openephysrawio.py` filters the file out by name and leaves the event channel commented out,
marked "not implemented yet" — so unlike the binary format there is no neo answer to prefer over.
`open_ephys_legacy.py` reads it: plain ASCII, no 1024-byte header, lines of `<sample number> <text>`.

Three things about that file are easy to get wrong and are pinned by tests. Its sync preamble
(`Software time:`, `Processor: N start time:`) is *consumed for the rate and withheld from the
list*, exactly as the binary format's `sync_messages.txt` is parsed for its epoch rather than shown —
a preamble places the clock, it is not something a person wrote. The rate comes only from the
`start time:` line, because `Software time:` carries a 1 MHz software clock and reading the rate
from there divides every message by about 33. And times are `stamp / rate` with **no** rebasing on
the first recorded sample, because that is the axis neo puts the samples on
(`_segment_t_start` is `timestamp0 / sampling_rate`); subtracting the start would offset every note
from the trace it describes. A recording whose rate cannot be established keeps untimed notes
rather than notes pinned to zero (D-078). Open Ephys' own stamp is known upstream to keep running
while recording is paused; that is the file's claim and is reported as the file makes it.

**The plot-or-prose test is numeric, not `isdigit`.** `str.isdigit` is False for `-1`, `+1` and
`1.5`, all of which are logic levels. A format labelling its lines that way would have them skipped
as unplottable *and* listed as messages, one row per edge. Open Ephys is not currently such a
format — it writes states as `±1` but neo pairs them into epochs and keeps only the rising `"1"` —
so this is correctness, not a fix for an observed failure. `_is_numeric_label` is shared by
`_event_labels` and `_channel_messages`, which are complementary and must not drift apart.

**The panel disambiguates a source only when it has to.** Two record nodes of one session write the
same stream directory name under different `Record Node N` parents, so labelling a row by file name
alone put the same text on both and a note could not be attributed to the rig that wrote it.
`_display_names` extends a label with parent directories only as far as it takes to make it unique;
a source that collides with nothing keeps the bare file name it always had.

## 2026-08 · D-086 · The last of libmpv goes, including the arm that measured it

**Context:** D-075 replaced libmpv with PyAV and removed it from the product, the packaging, and
CI. Two things survived that removal. `tests/benchmarks/test_seek_backends.py` kept a libmpv
comparison arm — `import mpv`, a `ctypes.util.find_library` patch, a headless-player fixture and
three benchmarks — gated behind `AVIALSYNC_BENCH_LIBMPV=1` so it skipped by default. And every
working copy that had built a Windows bundle before D-075 still held `packaging/media/`, 384 MB of
staged DLLs including `libmpv-2.dll`.

Neither reached a user. The directory is gitignored and nothing is tracked in it, the PyInstaller
spec stages no media at all, and the arm was opt-in. What they cost was subtler: they made "is
libmpv gone?" a question that could not be answered *yes*, and the arm was the only reason a second
video backend still had to be installable anywhere.

**Decision:** the comparison arm is deleted and the stale media directory with it. PyAV is the only
video backend that exists in this repository, in any form, including test harnesses.

**The measurements are kept; the ability to re-take them is not.** BLUEPRINT.md's "Measured scrub
baseline" table holds the libmpv figures — 330 / 338 / 333 ms against PyAV's 117 / 3 / 1 ms — and
that table is now marked as a record rather than something the suite reproduces. Re-deriving those
three numbers would have meant keeping a whole second backend reachable forever, and nothing
depends on them: they are the *evidence for* a decision already made, not an input to a live one.

**Two guards, because the arm is how the last one persisted.**
`test_no_python_in_the_repository_imports_mpv` walks every module under `src/` and `tests/` and
rejects an `mpv` import anywhere, and `test_the_scrub_benchmark_measures_one_backend` rejects the
*shape* the arm had — an environment-variable gate naming a video library, and a `find_library`
patch — rather than only the import. Both check parsed modules or comment-stripped text, so this
history can still be described in a docstring without tripping the rule that enforces it. That
pattern is D-075's and is deliberately reused.

**Alternatives rejected:** leaving the arm because it skips cleanly — skipping is exactly why it
survived a removal that was otherwise complete, and a permanently-skipped test is a claim nobody
checks. Deleting the libmpv column from BLUEPRINT.md along with the arm — the numbers are the
justification for D-075, and a decision that deletes its own evidence cannot be reviewed later.

**Consequences:** `pytest tests/benchmarks --benchmark-only` reports one fewer skip group; the file
is 174 lines instead of 300. `packaging/media/` is a stale-artefact path on old working copies
only — `.gitignore` keeps its rule, because the rule is what stops those 384 MB being committed by
someone who still has them.


## 2026-09 · D-087 · Every user-visible mutation goes through a command bus in `core/`

**Context:** the application could not answer "has this session changed?". There was no dirty flag,
no `setWindowModified`, and no single place a mutation passed through: offsets changed a spin box,
annotations changed a table, an accepted fit changed a `TimeMap`, and nothing observed all three.
Three consequences followed — the window title was the constant string `"AvialSync"`, closing never
prompted or preserved, and nothing could be undone.

**Decision:** every user-visible mutation is a `Command` executed against a `Document` in
`core/document.py`. Dirty state, undo, and autosave all derive from that one log rather than being
tracked separately.

Two constraints on the implementation, both load-bearing:

1. **Inverse operations, never state snapshots.** A snapshot of a session with 128 channels of
   pyramid metadata per undo step would consume the 2.5 GB idle-RAM budget within roughly twenty
   edits. An offset command is a source id and two floats — about 80 bytes. The log caps at 200.
2. **The bus is headless.** `core/` may not import PySide6 (architecture rule 2, enforced by test),
   so `QUndoStack` cannot live there. The bus is plain Python with callback observers; a thin
   `ui/undo_adapter.py` wraps each command in a `QUndoCommand`. This is not negotiable for
   convenience: the same rule is why `core/` is unit-testable without a display.

Notification is coalesced at 20 Hz (the D-047 pattern). A `QDoubleSpinBox` drag emits
`valueChanged` continuously; an uncoalesced dirty signal would repaint the title on every step and
breach the 8 ms UI-callback target, and would push two hundred commands where one belongs.

**Alternatives rejected:** a boolean `_dirty` set by hand at each call site (it is wrong the first
time someone adds a mutation and forgets — the failure is silent and the cost is a user's work);
snapshot-based undo (RAM budget, above); `QUndoStack` in `core/` (breaks the headless guarantee).

**Consequences:** the mutation list is now a closed set, enumerated in `UX_FOUNDATIONS_PLAN.md`
WP-1 step 4. Adding a mutation outside it requires amending that list. `.avv` goes to schema v7.

**Amendment (0.1.6):** `reset_session()`, added after this entry was drafted, belongs in that list
and is the most destructive member of it — one sidebar button clears every pane, annotation, and
recorded message, with no confirmation and no undo. It is also the one command whose inverse
legitimately needs a bulk snapshot rather than a small inverse operation. That is permitted for
reset alone, capped at one retained pre-reset state held only while the command sits on the undo
stack; it is not a licence to generalise snapshotting, which is the thing this entry exists to
forbid. Note also that a reset sets `_session_path = None`, so hot exit (D-089) must clear the
recovery snapshot on reset rather than overwriting a good one with an empty workspace.

## 2026-09 · D-088 · Opening is never blocked; the user is informed instead

**Context:** "dirty" is ambiguous in English and the ambiguity was producing two different bad
designs. It can mean the *document* has unsaved changes, or that the *data* has quality problems.
Both were unhandled, and the obvious fix for each — a modal "save your changes?" gate, and a modal
"this file has gaps" warning — would have made the application worse in the same way: by standing
between a scientist and their recording.

**Decision:** the application never refuses to open a file, and never blocks to tell the user
something. Both dirtinesses are informational, on a persistent surface, and neither is a gate.

| Term | Means | Surfaced as | Never |
|---|---|---|---|
| Document dirty | unsaved session changes | `[*]` in the title, Save affordance in the status bar | a modal in front of Open / drop / Open Recent / quit |
| Data dirty | gaps, NaN and sentinel runs, missing container metadata, VFR declared as CFR, dropped frames, no accepted TimeMap | a per-source quality badge expanding to specific findings with jump-to-time | refusing the load, or silently "fixing" it |

A damaged or unusual file loads as far as it can; what could not be read is reported per source.
Partial success beats refusal. The only modals that remain are dialogs the user explicitly asked
for, and errors offering named recovery actions.

**Alternatives rejected:** the conventional save-prompt (it is the industry default, and it is a
gate — D-089 shows the better answer was already implied by this codebase's own close contract);
refusing to load pathological files (the tool exists to inspect real recordings, which are
pathological; TESTING.md already generates VFR, dropped-frame, no-metadata and sentinel fixtures
precisely because those are the normal case).

**Consequences:** every current and future `QMessageBox` in a load path is a rules violation. The
quality badge needs no new detection work — the loaders already produce `SourceInspection`; it was
simply never shown as a first-class state.

## 2026-09 · D-089 · Quitting always proceeds and never loses work (hot exit)

**Context:** `MainWindow.closeEvent` already documents "Always close" — the window used to
`event.ignore()` while a job ran, so a wedged probe on a network share trapped the user in an
application they could not quit. That was fixed. But the fix was only half of the contract:
`session_controller.autosave()` returns early when `window._session_path is None`, so a session
that had never been saved had *no protection at all*. Load four cameras, tune offsets, accept a
fit, drop forty annotations, never pick Save Session — and quitting discarded all of it, silently.

**Decision:** quitting keeps proceeding without a prompt, and becomes lossless. Autosave writes to
the session path when one exists and to a recovery snapshot in `QStandardPaths.AppDataLocation`
when one does not. `closeEvent` writes a final recovery snapshot unconditionally, in the existing
ordering — state captured before `video_grid.shutdown()` clears the panes, as that docstring
already requires. On the next launch, a newer-than-its-file snapshot surfaces a **non-modal** bar
offering Restore or Discard.

This is hot exit, and it is the resolution of an apparent conflict rather than a compromise: the
conventional save-prompt would have contradicted both the existing "always close" contract and
D-088. Making the exit lossless satisfies both.

**Alternatives rejected:** a save-on-quit confirmation (a gate, contradicts D-088, and still loses
work if the process dies rather than quits); autosave only for named sessions (the status quo — it
protects exactly the sessions that were already safe); writing recovery into the user's own
directories (it is app state, not their document, and it must not appear in their file manager).

**Consequences:** a crash mid-work is now recoverable to the last autosave interval rather than
total. The recovery snapshot uses the `.avv` v7 schema plus `recovered_at` and the original path.
`tests/test_hot_exit.py` guards it.

## 2026-09 · D-090 · Every overlay drawn on video is a registered, toggleable layer

**Context:** the overlay situation had drifted in both directions at once.
`ui/video_overlay.py::PaintCanvas` carries `set_point_labels_visible()` and `set_legend_visible()`
— and **neither has a production caller**: `set_legend_visible` has none at all, and
`set_point_labels_visible` is reached only from `tests/test_video_pane_timing.py`. Nothing in
`src/` invokes either. A previous author knew the toggles were needed, built them, and had nowhere
to put the control. Meanwhile the OSD readout, the camera name label, and the tracking skeleton are
drawn with no toggle at all. Adding the next overlay without a registry adds the next method that
only a test can reach.

**Decision:** every graphic composited over a video frame is a registered `OverlayLayer` with a
stable id, label, group, default, and a checkbox in **View → Overlays**. Per-camera overrides live
in the pane context menu. Visibility persists in `.avv` and routes through the command bus, so it
is undoable. Overlays contributed by plugins register the same way and get their checkbox
automatically — the registry is the extension point, documented in the plugin guide.

One layer is registered and **locked visible**: the D-010 "No Footage" placeholder. Hiding it would
let a blank pane be mistaken for black footage, which is the exact misreading D-010 exists to
prevent. It appears greyed with an explanatory tooltip rather than being omitted, so the inventory
stays complete and the reason is visible rather than folklore.

**Alternatives rejected:** a fixed set of hardcoded checkboxes (the next overlay is added without
one, and the registry test is what makes that impossible); per-pane toggles only (a four-camera rig
would need the same click four times); leaving chrome such as the OSD untoggleable on the grounds
that it is "not really an overlay" (it occludes footage, which is the only criterion that matters).

**Consequences:** `tests/test_overlay_registry.py` enumerates the registry against an expected
inventory, so drawing over a frame without registering fails CI. The seven existing overlays are
migrated in WP-4; no drawing code changes.

## 2026-09 · D-091 · Long work is never modal

**Context:** the import path raises a modal `QProgressDialog`. The performance budget allows 60 s
for a 1 GB CSV — a full minute during which the application cannot be touched, for work that
`ui/job_manager.py` is already running on a worker with cooperative cancel and stall detection. The
job model was correct; the presentation was blocking for no reason. The proxy-generation dialog had
the same shape.

**Decision:** anything that can exceed roughly 500 ms reports through a status-bar activity area, a
jobs panel, and a notification strip, with cancel wired to the existing JobManager path.
`QProgressDialog` is banned from `src/`, asserted by a grep test. A modal is permitted only for a
dialog the user explicitly opened, or an error offering named recovery actions.

Update rate is capped at 20 Hz (D-047's pattern), and the activity area is never repainted from the
60 Hz clock tick.

**Alternatives rejected:** a modal with a cancel button (still blocks inspection of the data
already loaded, which is the whole point of the application); a spinner with no cancel (JobManager
already supports cancel; discarding that is a regression).

**Consequences:** `ui/job_manager.py`'s existing state, cancel, and stall-detection machinery
becomes visible for the first time. Its threading does not change — only signals are added.

## 2026-09 · D-092 · One registry owns each user-visible concept

**Context:** three symptoms of the same cause. The File menu says `"Open Video(s)…"` while the
sidebar button for the same command says `"Open Videos"`. Real preferences are spread across View
menu radio groups and five separate `QSettings("AvialSync", "AvialSync")` construction sites.
Overlay visibility had no owner at all. Each is a case of the same user-visible fact being defined
in more than one place, which drifts by default rather than by accident.

**Decision:** one registry per concept, and it is the authority.

- `ui/action_registry.py` — id, label, category, default shortcut, icon, enablement. A menu item
  and a button invoking the same command read the same entry and cannot diverge. It extends the
  existing `_reg()` helper rather than replacing it, so `shortcuts_dialog.py` keeps deriving from
  live `QAction`s (D-022.6) — that property is preserved, not traded away.
- `core/settings_schema.py` — key, type, default, label, group, help. The Preferences dialog is
  *generated* from it; a hand-built dialog is how "Reset to default" gets forgotten.
- `ui/overlay_registry.py` — per D-090.

Adding a second place to define one of these is a rejected PR.

**Alternatives rejected:** a shared constants module (it holds strings but cannot hold enablement,
shortcut conflict detection, or generated UI, so the second authority reappears); fixing the two
labels by hand (fixes today's instance, not the mechanism).

**Consequences:** the action registry is also the seam for the `main_window.py` split that
BLUEPRINT still lists as an open P2 maintainability item — the UX goal and the maintainability goal
turn out to be the same work. D-051 governs how: composition, never Qt-slot mixins.

## 2026-09 · D-093 · High-bit-depth video is windowed in the decode worker

**Context:** the project explicitly supports 12-bit greyscale, and had no display control for it —
no brightness, contrast, gamma, levels, histogram, or false colour anywhere in `ui/` or `engine/`.
Most 12-bit scientific footage therefore displays as near-black or washed out. The obvious fix, a
brightness slider on the pane, does not work: `engine/pyav_reader.py::to_rgb_array` calls
`frame.to_ndarray(format="rgb24")`, and for 12-bit input swscale performs the 12→8 reduction
*there*, with a fixed shift. **The dynamic range is gone before any UI code sees the frame.** A
pane-level control would be stretching data that had already been discarded.

**Decision:** display levels are a decode stage, in `engine/display_pipeline.py`, between decode
and `QImage`. High-bit-depth sources convert at native depth (`gray16le`), pass through a
65536-entry `uint8` LUT, and emit `QImage.Format_Grayscale8`. Eight-bit colour keeps the existing
`rgb24` path, with an identity LUT short-circuiting the stage so ordinary footage pays nothing.

**The LUT never runs on the UI thread.** Applying it in `paintEvent` would turn a 2 ms budget into
a 3 ms violation on every frame. It runs in the decode worker, which already exists and already
parallelises because PyAV releases the GIL.

`PyAVReader._store` keeps caching `av.VideoFrame` **pre-conversion**, so a levels change costs a
re-conversion rather than a re-decode. A second-level cache of converted 8-bit buffers is keyed by
`(frame_index, levels_generation)`.

**Expected cost, to be measured rather than assumed:** a 1.56 M-pixel LUT gather is roughly 1–3 ms.
`Format_Grayscale8` writes one third the bytes of `Format_RGB888` on both conversion and upload,
because swscale's gray→RGB triplication disappears — so for greyscale sources this path is
plausibly *faster* than what ships today, and caching at 2 bytes/px against rgb24's 3 uses *less*
memory. The one number that moves is cache-resident drag scrub, 3 ms → ~6 ms against a 50 ms
budget. The genuine unknown is whether `to_ndarray("gray16le")` is as cheap as `rgb24` in PyAV's
swscale path; if it is not, the fallback is indexing the native frame's planes directly.

**Alternatives rejected:** a pane-level brightness filter (operates on already-destroyed data —
this is the entire point of the entry); converting at native depth for all sources (pointless cost
for 8-bit colour, which is most footage); applying the LUT on the UI thread (budget).

**Consequences:** this package must not change *which* frame is shown, only how its pixels map —
D-084 and the exact-frame golden tests are untouched by it. `tools/make_fixtures.py` gains a 12-bit
fixture with known pixel values. Benchmarks are required before it ships, not after.

## 2026-09 · D-094 · Categorical colour is validated in CVD space and never carries meaning alone

**Context:** `ui/theme.py::marker_color` is carefully built — hues spread evenly for maximum
separation, offset by half a step so no marker lands on the defect red, lightness derived from the
live palette so the sequence stays legible on light and dark surfaces. The reasoning in its
docstring is sound. It is nonetheless the wrong palette, for a reason the docstring does not
consider: even spacing around the hue wheel is precisely the pattern that collapses under
deuteranopia. In a seven-step wheel, the entries near hue 0.07 and 0.36 are a red/green pair that
merge into a single colour for roughly 8 % of male viewers. `ui/tracking_colors.py::POINT_COLORS`
is a hardcoded ten-colour Material list with several of the same confusions.

**Separation in hue is not separation in perceptual space, and neither is separation under CVD.**
In a scientific viewer where colour encodes channel identity, that is a correctness problem, not a
matter of preference.

**Decision:** categorical palettes are validated by simulating deuteranopia, protanopia, and
tritanopia and asserting a minimum perceptual distance between every pair — `tests/test_palette_cvd.py`.
Okabe–Ito is the default. Additionally, colour is never the sole carrier of meaning: pair it with
dash pattern, marker glyph, or a direct label.

**Scope note, because these are two different kinds of change.** Swapping the palette is an
appearance change and therefore a legal theme change under the existing palette/font-only rule.
Redundant encoding alters what a plot looks like structurally and needs its own DECISIONS entry
before it ships. Do not fold the second into the first.

**Alternatives rejected:** keeping the hue-wheel walk and adding a "colourblind mode" setting (the
default should be correct; a mode most affected users never find is not a fix); relying on the
existing defect-red avoidance (it solves a different problem — telling a defect from a marker, not
telling two markers apart).

**Consequences:** `marker_color`'s docstring reasoning is preserved for the properties it does get
right (palette-derived lightness, defect-red avoidance) and its hue-spacing rationale is replaced.
The test makes a future regression to an evenly spaced wheel fail CI.


## 2026-09 · D-095 · Plugin discovery is deferred and warmed on a background thread

**Context:** launching the application blocked the UI thread for seconds before
the window appeared. Reported from the field as "UI thread blocked for 4584 ms",
then 1646 ms on a second run — the shrinking figure on a warm file cache being
itself the signature of import IO rather than computation.

Profiling `MainWindow.__init__` put 469 ms of a 509 ms construction inside
`LoaderRegistry.__init__` → `_discover()` → `_load_builtins()`, of which
`loaders/neo_loader.py` was 224 ms and `loaders/aol_eks_loader.py` 212 ms. `neo`
pulls in scipy and quantities; the AOL loader pulls in h5py. The registry
imported every built-in loader eagerly, inline, in the window constructor.

That is module IO on the UI thread, which architecture rule 3 forbids. It was
present in the shipped v0.1.6 — measured at 266–272 ms on the release tag under
the same probe — so it is not a regression from Phase 7, and the field figure is
the same defect on a cold cache behind on-access virus scanning.

**Decision:** `LoaderRegistry.__init__` no longer discovers. Discovery runs once,
guarded by a lock, triggered either by `start_warmup()` on a background thread or
by the first real use. Every public accessor — `loaders()`, `sessions()`,
`find_best_loader()`, `find_best_session()`, and the `plugin_errors` property —
calls `ensure_discovered()` first, so no caller can observe a half-discovered
registry. `MainWindow.__init__` calls `start_warmup()` and moves on.

`plugin_errors` became a property for this reason specifically: reading the raw
list mid-warm-up would have **Help → Diagnostics** report that every plugin
loaded fine, which is worse than the slow start it replaced.

The warm-up is a plain `threading.Thread`, not a `QThread`: `core/` may not
import PySide6 (rule 2), and `ui/diagnostics.py` already starts its startup
probes exactly this way.

The lock guards the whole discovery rather than just a flag because
`engine/drop_worker.py` already queries this registry from a worker thread — two
threads can arrive concurrently and must not both import.

**Measured:** `MainWindow` construction 373 ms → 41 ms, and the UI heartbeat goes
from a reliable single ~280 ms stall per launch to **zero stalls**.

**Alternatives rejected:** importing loaders lazily per-format (the registry must
score every candidate with `can_open` to pick one, so it needs the classes);
constructing the registry off-thread entirely (it is reached synchronously from
drop handling, so somebody still has to wait — deferring plus warming puts the
wait where it cannot be seen); keeping discovery in `__init__` and accepting the
cost (it is a rule-3 violation, and four seconds before a window appears reads as
a hang).

**Consequences:** constructing a `LoaderRegistry` no longer has discovery side
effects. Four existing tests asserted those side effects at construction and now
call `ensure_discovered()` explicitly; their assertions are unchanged. Two of
them also asserted `registry.loaders` rather than `registry.loaders()` — a bound
method, always truthy — so they had been asserting nothing; both now call it.
`tests/test_startup_responsiveness.py` guards the shape of this fix, asserting
that `MainWindow.__init__` completes with `_discovered` still false, which cannot
pass by accident the way a wall-clock budget could on a loaded CI machine.

**Amendment (2026-09, from CI).** Two things in the paragraph above did not
survive contact with the test matrix, which ran on this branch for the first
time three weeks after the fix landed.

*The metadata read moved back to the caller's thread.* macOS with Python 3.11
segfaulted twice, at 17% and 82% of the suite, with the same two stacks: the
warm-up thread inside `importlib.metadata.entry_points`, building an
`EntryPoint` per line of every installed distribution, and the main thread
garbage-collecting inside pytest-qt's setup hook. `start_warmup` now reads that
metadata before the thread exists and hands it a plain list. The expensive half
— importing neo, scipy and h5py — is what this decision is about and stays on
the thread; the half moved back measures 1.5 ms per group on 3.11 and 5 ms on
3.12. A suite that builds hundreds of windows starts hundreds of warm-ups,
which is why CI found this and a developer machine does not.

*The guard's assertion was a race.* "`MainWindow.__init__` completes with
`_discovered` still false" is exact only when the imports are cold. Run after
any test that already imported neo, scipy and h5py, the warm-up finishes inside
the constructor and the flag is legitimately true — the test passed alone and
failed in a full run. It now records the thread `_discover` runs on and asserts
the main thread is never it, which is the contract this entry actually states.

## 2026-09 · D-096 · A decode thread that will not stop is detached, never destroyed

**Context:** closing the window printed
`QThread: Destroyed while thread '' is still running`. A decode thread is created
as `QThread(self)` in `ui/video_pane.py`, parented to its pane. `_shutdown_decoder`
waits `_DECODER_STOP_TIMEOUT_MS` (3 s) for it; on timeout it logged and carried
on, so the pane was then destroyed with a running QThread as its child. Qt
destroys children with their parent, and destroying a running QThread prints that
warning and can abort the process. Closing with a camera mid-seek was enough to
reach it.

Waiting longer is not available: `MainWindow.closeEvent` guarantees the window
always closes, because being unable to quit is a worse failure than an abandoned
background job. So the thread has to outlive the pane.

**Decision:** on timeout, detach the thread from its parent and retain it, with
its worker, in a module-level set until `finished` fires. This is the mechanism
`ui/job_manager.py` already uses for the identical hazard, and reusing it keeps
one pattern rather than two. `drain_abandoned_decoders()` mirrors the job
manager's drain for tests and interpreter shutdown, where a live QThread makes Qt
abort and turns a clean test run into a crash report.

The worker is retained beside the thread for the reason HANDOUT trap 0a records:
a QObject moved to a QThread with no owning Python reference is collected out
from under it.

Decode threads also gained an object name (`avialsync-decode:<file>`). The empty
`''` in the original warning was the default name, which is why the message named
neither the pane nor the camera.

**Alternatives rejected:** `QThread.terminate()` (on a thread blocked in Python it
deadlocks against the GIL — worse than the job it stops, and already rejected in
`job_manager`); a longer timeout (moves the failure rather than removing it, and
delays the close the user asked for); creating the thread unparented from the
start (the parent is what keeps it alive during normal operation).

**Consequences:** the warning is gone, and a wedged decoder can no longer abort
the process on close. The trade-off is unchanged and still deliberate: the window
closes, and a decoder that will not stop is abandoned rather than waited for.
`setParent(None)` is called from the UI thread, which owns the QThread *object* —
that is what makes it legal while `run()` is still executing.

## 2026-09 · D-097 · There is one undo stack, and it is the Document

**Context:** `UX_FOUNDATIONS_PLAN.md` WP-2 specified wrapping each
`core.document.Command` in a `QUndoCommand` and pushing it onto a `QUndoStack`
owned by `MainWindow`. That is the conventional Qt shape and it is what the plan
said to build.

Implementing it exposed the problem. `Document` is already an undo stack: it
holds the ordered history, coalesces continuous edits so a two-hundred-step
spin-box drag stays one entry, bounds itself at `MAX_LOG_ENTRIES`, releases the
bulk state a reset retains, and — the load-bearing part — derives *dirty state*
from where the save point sits in that same history (D-087). A `QUndoStack`
beside it would be a second history that has to agree with the first about
depth, coalescing, eviction, and the clean index.

They would not stay agreed. `QUndoStack` has its own `setClean`/`isClean`, its
own `mergeWith`, and its own limit. The first divergence would be silent and
would look like one of two bugs: the title claiming saved while edits remain, or
Undo stepping to a state the document had already discarded.

**Decision:** do not add a `QUndoStack`. `ui/undo_adapter.py` is the Edit menu
rather than a second stack — two `QAction`s whose text and enablement follow the
document through `Document.observe_log`, calling `undo`/`redo` against the live
`WindowMutationTarget`. One history, one clean point, one authority.

`observe_log` was added for this. `observe_dirty` fires only on a clean/dirty
transition, which is the wrong granularity for a menu: recording a second
command while already dirty changes what Undo would reverse and what it should
be called, but crosses no transition at all.

Undo labels are the command's own `label`, so an action is named in exactly one
place — the same reasoning as D-092. "Undo" alone tells a user nothing; "Undo
Set offset for cam2.mp4 to 1.240 s" tells them whether they want it.

**Alternatives rejected:** the planned `QUndoStack` mirror (two histories, above);
making `QUndoStack` the authority and reducing `Document` to a recorder (moves
dirty state into Qt, breaking the headless guarantee D-087 exists to keep, since
`core/` cannot import PySide6); a `QUndoView` panel (needs the Qt stack, and the
Edit menu already answers "what will Undo do" through its label).

**Consequences:** this deviates from a written plan step, which is why it is
recorded here rather than left as a silent implementation choice. Anything later
wanting Qt's undo widgets — `QUndoView` in particular — has to adapt them to
`Document` rather than introducing a parallel stack. `tests/test_undo.py`
asserts the menu and the document never disagree about enablement or label.

**Amendment (2026-09, measured).** The performance prediction in this entry was
wrong, and the benchmark it demanded is what caught it. Measured at 1440×1080 on
the development machine, `tests/benchmarks/test_bench_display_pipeline.py`:

| Path | Median |
|---|---|
| `to_ndarray("rgb24")` of a 12-bit frame | 0.96 ms |
| native `to_ndarray` at the source's own format | ~0.00 ms (a view, not a conversion) |
| windowed: native + lookup gather → `Format_Grayscale8` | 3.38 ms |

So the windowed path is roughly **3.5× slower than the `rgb24` path it
replaces**, not faster. The reasoning above — that emitting one plane instead of
three saves two thirds of the bytes — was sound as far as it went and is
irrelevant: the conversion is not where the time goes. Reading the frame at its
native depth is essentially free, because it is a view over the plane the
decoder already produced. The cost is entirely the lookup gather, ~3.3 ms for
1.56 M samples, and it is memory-bound.

Two things follow, and neither changes the decision.

**It is still comfortably within budget.** The gather runs on the decode thread,
inside operations that are already far more expensive: exact seek is measured at
117 ms against a 250 ms budget, so 3.4 ms is noise, and the cache-resident drag
scrub goes from 3 ms to roughly 6 ms against a 50 ms budget. Ordinary 8-bit
colour is untouched — it never enters this path.

**An `np.clip` before the gather cost 1.2 ms of the original 4.5 ms**, for a
bounds check the index range can provide instead. The table is now sized to the
sample's *storage container* (65536 entries for anything above 8 bits) while its
*scale* still comes from the format's significant bits, so every value a decoded
array can hold is a valid index and no per-frame clip is needed. Those two sizes
are different and conflating them is the bug to watch for; both are asserted.

The open question this entry flagged — whether native conversion costs more than
`rgb24` — is answered: it costs nothing. The prediction that the whole path
would therefore be faster did not follow, and should not have been written as
though measurement were a formality.

**Amendment (2026-09, measured).** The mechanism this entry gave was wrong, and
building the simulation is what exposed it. The claim was that even hue spacing
collapses under **deuteranopia**, and that the confusable pair is a red and a
green. Neither is true of the palette actually in use.

Simulated at severity 1.0 over the seven-colour wheel, minimum separation:

| | wheel | Okabe-Ito |
|---|---|---|
| deuteranopia | 0.080 | 0.094 |
| **protanopia** | **0.025** | **0.084** |
| tritanopia | 0.111 | 0.091 |

The failure is under **protanopia**, and the pair is the wheel's blue
`(48, 74, 232)` and its purple `(179, 48, 232)`, which both simulate to almost
exactly `(34, 84, 240)`. Deuteranopia leaves the wheel tolerable. Even spacing
guarantees *angular* distance and says nothing about where those angles land
once two cone responses are gone — that part of the original reasoning stands,
it simply named the wrong deficiency and the wrong pair.

The decision is unchanged and the improvement is real: 3.3× under protanopia,
removing a pair that was genuinely one colour. The honest cost is that
Okabe-Ito is **1.2× worse under tritanopia** (0.091 against 0.111). That trade
is deliberate — a palette is only as good as its worst pair, and 0.025 is a
failure in a way that 0.091 is not.

Two implementation findings, both measured, both now pinned by tests:

**The palette cannot be fed through `on_surface`.** Solving each colour's
lightness against the live surface, which is what every other mark in
`theme.py` does, takes the worst pair from 0.094 to 0.040; normalising
saturation too takes it to 0.004, which is one colour. Most of Okabe-Ito's
separation lives in the *differences* between its lightnesses. It is therefore
used as designed, with a uniform +0.08 lightness lift on dark surfaces that
preserves those differences.

**It is seven colours because seven is what stays distinguishable.** Okabe-Ito
is eight including black, which is unusable here — black is the text colour on
light and invisible on dark. A first draft invented a violet to keep the count
at eight and that dropped protanopia to 0.048, below the floor. The palette is
exactly `MARKER_COLOR_COUNT`, and a test asserts that adding a colour breaks it.

Gated by `palette/colour_vision_safe`, default on. The old wheel remains
reachable for anyone who prefers it, which is also what makes the two
measurable side by side.


## 2026-09 · D-098 · A pane's minimum height is the window's minimum height

**Context:** three commits, each locally reasonable, walked the window's minimum
height past what a small display can show. `628d8bf` established the guarantee —
videos, 3D, plots, Data Streams and the transport all usable at 640×480, with
every workspace surface set to an `Ignored` horizontal policy so nothing could
widen the window from below. `64756f3` then rebuilt the 3D pane's header as a
three-row grid to keep the pane narrow, which cost 36px of *height* nobody was
watching. `484440f` raised the video grid's floor to the empty state's own
minimum, so five stacked controls would stop drawing as 2px slivers. The result
was a window that could not be resized below ~523px tall on macOS: the compact
workspace test had been failing for three weeks.

It failed only on a real window manager. CI runs Qt's `offscreen` platform,
which announces "This plugin does not support propagateSizeHints()" and lets
every resize succeed regardless of what the layout demands. A test that asserts
only the achieved size is therefore green in CI on any machine and red on every
developer's.

**Decision:** chrome and placeholders degrade; they never raise a floor. The
empty state scrolls (`QScrollArea`, `ui/empty_state.py`), so it keeps every
control at its natural size when the video area is short instead of either
squashing or growing the window. Floors belong on content that scales with the
space it gets: `VideoGrid.BASE_MIN_HEIGHT` (72) and the 3D canvas (88, lowered
from 140). A compact-viewport test asserts `minimumSizeHint()`, not just the
size the window manager granted, so the guarantee is checked where CI can see
it.

**Alternatives rejected:** capping the raised floor at whatever still fits
480px (a minimum computed from the current window size is a feedback loop, and
the number is font- and platform-dependent); putting the empty state's controls
behind an elide or a smaller font (it is the first thing a new user sees);
relaxing the test to `height() <= 480` (that is the guarantee, not a detail).

**Consequences:** any widget added over the video area has to survive
`BASE_MIN_HEIGHT` on its own terms. Adding a row of chrome to the 3D header, or
a fifth stacked surface to the workspace, now shows up as a failing compact
test rather than as a window somebody cannot shrink. The 3D canvas floor is the
budget's slack: if a future surface needs height, that number is where it comes
from, and it is already close to the point where a pose stops being readable.

## 2026-09 · D-099 · A corrected tracking point is an overlay on the data, never a rewrite

**Context:** pose estimators are wrong sometimes — an occluded nose lands on the
wall, a paw jumps to the shadow of a paw, a marker swaps between two animals.
Until now the only remedy was to leave the session, edit the CSV, re-import it,
and rebuild the sidecar cache. The error is visible in the pane; the fix was
not available there. "Fix Tracker" makes the marker draggable in every video
pane at once.

The obvious implementation is the wrong one. Writing the corrected coordinate
into the pose CSV, or into the pyramid cache derived from it, would destroy the
model's own output in the act of disagreeing with it — and the recording is the
one thing in this application that cannot be regenerated. It would also make
the edit unundoable in any honest sense: an undo that rewrites a file is not a
reversal, it is a second edit that happens to arrive at the old number.

**Decision:** a correction is a **sparse override**, held in
`core/point_edits.py::PointEditStore` and keyed by
`(source_id, body part, sample index)`. The overlay consults the store when it
reads a coordinate; the pose file and its `.avialcache/` sidecar are never
opened for writing. Every drag goes through the command bus as a
`SetTrackedPointCommand` carrying the *previous override or its absence* — so
undoing the first correction of a point restores the prediction rather than
pinning the old coordinate as a correction of itself (rule 14, D-087).

**A correction lives beside the pose file, not in the session.**
`core/point_edit_sidecar.py` writes `<pose file>.avialfix.csv` — a
`#`-commented header plus `frame,bodypart,x,y` — in the source's own directory,
the moment the correction is made rather than when the session is saved. Three
reasons, in order of weight:

1. *A correction is a fact about the recording, not about a viewing
   arrangement.* Reopening the same pose file in a new session showed none of
   them, and a collaborator handed the data folder got none either. That is the
   wrong binding for an assertion about where a body part was.
2. *Hand corrections are collected data.* Two hundred careful drags sitting in
   RAM until somebody remembers Ctrl+S is the wrong default for work that
   cannot be regenerated. The single funnel every correction passes through
   (`WindowMutationTarget.set_tracked_point`) persists it — drag, undo, and redo
   alike.
3. *A scientist has to be able to check it.* CSV over JSON so it opens in pandas
   or a spreadsheet with no parser of ours; the provenance header is comment-
   prefixed, which both `polars.read_csv(comment_prefix=)` and
   `pandas.read_csv(comment=)` skip.

The `.avv` (schema **v8**, `point_edits`) then records a **count per source**,
not the coordinates. One authority for the corrections themselves, while still
making a missing or emptied sidecar *reportable* — "this session recorded 47
corrections for eks.csv and its corrections file holds 12" — instead of
silently showing fewer points than the user left behind. The one exception is a
source whose folder cannot be written (an archived acquisition on read-only
media): those corrections go into the session, the record says
`"storage": "session"`, and the user is told which they got. Losing the work is
not among the options.

Not in `.avialcache/`: that directory is derived state, rebuilt from a content
hash and safe to delete. Corrections are irreplaceable human work, and a cache
clear must not eat an afternoon of it. And when the last correction for a source
is undone the sidecar is rewritten *empty* rather than removed — an inode is
cheaper than any rule that lets this application delete a file in a data
directory.

**Considered and reversed:** the first implementation stored corrections in the
`.avv` alone. It is simpler, it needs no write into the user's data directory,
and it is wrong for reason 1 above — which only becomes visible the second time
someone opens the same recording. Recorded here so it is not reintroduced as a
simplification.

Keyed by **sample index, not by time**: an offset or a newly accepted TimeMap
changes when a sample is shown without changing which sample it is, and a
correction has to survive that. Relinking a moved pose file remaps the keys, or
the corrections would open silently orphaned.

Two consequences follow for what is drawn. A hand-moved coordinate is ringed
(`tracking.corrections`) so a correction is never mistaken for model output —
this is a scientific-provenance requirement, not decoration. And the grab
handles are a registered, *locked* overlay layer (`tracking.edit_handles`,
D-090): registered because everything drawn over a frame is, locked because
hiding them would leave the mode nothing to grab.

**The overlay's sampling authority changed with it.** It read `value_at`, which
returns the *nearest* sample; the pane shows the last frame at or before *t*
(rule 6). Between two frames the overlay could therefore name a coordinate
belonging to a frame that is not on screen. Harmless while it only drew;
wrong the moment a drag has to say which frame it corrected. `_sample()` now
goes through `sample_at`, with the coverage and gap checks `value_at` performed
internally added back explicitly.

**Alternatives rejected:** writing corrected values back to the CSV (destroys
the prediction, and the CSV is often shared between analyses); a corrected copy
of the sidecar cache (the cache is derived state and is rebuilt from a content
hash — a hand edit in it would vanish on the next import); mirroring the
corrections in both the sidecar and the `.avv` (two copies that must agree, and
the first time they disagree there is no rule for which wins — the count is a
check, not a second copy); wrapping the reader
so corrections also reach the plots and the 3D view (a `query` over a pyramid
with sparse overrides is a much larger change, and the pane is where the error
is seen and judged — the readers are unwrapped, so a plotted `nose_x` still
shows what the model wrote); interpolating a correction across neighbouring
frames (the user asserted one frame; spreading it invents data they did not
give).

The gesture lives in `ui/point_edit_tool.py::PointEditMixin`, not in
`PaintCanvas`: painting a marker and dragging one are separate concerns and the
combined module ran past the 500-line rule. The mixin derives from `QWidget`
rather than being a bare mixin, so the Qt calls it makes are declared where they
are used instead of being asserted about a host it cannot see.

**Consequences:** plots and the 3D view still show the imported prediction, and
that divergence is deliberate but must be documented wherever corrections are.
Exporting corrected pose data — a full corrected copy for analysis, or the
corrected frames alone in DLC's labeled-data layout for a retraining loop — does
not exist yet; the sidecar is the single place it would read from when it does.
`.avialfix.csv` is a well-formed CSV, so `LoaderRegistry.find_best_loader`
excludes it centrally: without that the generic CSV loader claims it on
extension alone and offers to import the user's own corrections back as a time
series beside the pose file they belong to. `PaintCanvas` becomes opaque to
the mouse while the mode is on, so it forwards wheel, middle-drag, double-click
and context-menu events to the video surface — the two widgets share a grid
cell and therefore a coordinate system, which
`tests/test_fix_tracker.py::test_the_pane_hands_the_pointer_over_only_in_edit_mode`
pins rather than assumes.

## 2026-09 · D-100 · One panel for what a person changed, one channel for what leaves

**Context:** the application had two answers to "what have I done to this
session" and neither was complete. Annotations had a table of their own;
corrections had nothing — the only way to find one was to spot its ring on the
video and remember the frame. Neither table was clickable, so "go back and look
at that again" meant scrubbing for it by hand.

Export was worse. Four menu items (annotations, snapshot, trimmed clip, data
slice) each with its own `QFileDialog` and its own modal completion box, plus a
**fifth** path — the annotation panel's own "Export CSV…" button, which
duplicated the menu item and wrote the file *synchronously on the UI thread*
while the menu path used a worker. The marker CSV layout was written out in
three separate places. A user who had flagged frames and corrected points had no
single place that said what they had produced or where it would go.

**Decision, part one: one review panel.** `ui/changes_panel.py` lists flagged
frames, labelled ranges, and corrected tracking points together, in time order.
They are the same kind of thing — a human judgement laid over a recording — and
a reviewer wants them in one place. Selecting a row **goes there**: it seeks,
selects the camera the change belongs to, and for a correction rings the body
part for a few seconds, because landing on the right frame with nine markers on
screen is only half of "show me that again". Deleting is one gesture for both
and both go through the command bus: an annotation is removed, a correction
restores the model's prediction (rule 14).

**Decision, part two: one export channel for the user's own work.**
`ui/controllers/changes_export_controller.py` and `ui/export_dialog.py` replace
the annotation export and its duplicate button. The dialog lists **one row per
artifact that actually has content** — nothing is offered for a recording nobody
corrected — with the destination pre-filled beside the data it came from and
editable, plus Browse. Everything selected is written by one worker
(`engine/changes_export_worker.py`) and reported in one line through the
notification strip, not a modal nobody asked for (D-091).

Snapshot, trimmed clip and data slice stay where they are. They render *a range
of the recording*; this renders *what a person did to it*. Folding them together
would put two different operations behind one verb.

Three artifacts, and the boundary between them is the question each answers:

- **Annotations CSV** — what happened, and when.
- **Corrected pose data** (`core/pose_export.py`) — what the analysis should
  use. A full copy with corrections substituted in, streamed row by row.
- **Retraining set** (`core/dlc_export.py`) — what the network should learn
  from. The corrected frames in DLC's `labeled-data` layout, with their images
  decoded from the video. Off by default: it decodes a frame per label, which is
  a choice rather than a default.

**Alternatives rejected:** one dialog absorbing every export including snapshot
and clip (mixes "render this range" with "here is my work" under one verb);
prompting per file at quit (a save-changes gate, which D-088 forbids outright,
and corrections are already durable the moment they are made — D-099); a
corrections export that only copies the sidecar (the sparse list is not what
anything downstream reads).

**Both new buttons are `ui/action_button.py::ActionButton`,** an ordinary
`QPushButton` that follows a `QAction` and triggers it. Qt's own answer here is
`QToolButton.setDefaultAction`, and using it is what put a tool button in a row
of push buttons in the Data Streams header — flatter, differently proportioned,
visibly not one of its neighbours. The action stays the single author of the
label, tooltip, enablement and checked state (rule 15); only the widget class
changes. Styling the tool button to match was not an option: application-level
QSS to restyle controls is banned.

The Export Changes dialog follows the shape `relink_dialog` and
`batch_import_dialog` already use — an explanatory line, a table with a control
per row, a standard button box, vertical header hidden — rather than the grid of
check boxes and line edits it was first built as. A dialog that invents its own
layout reads as a different application's. For the same reason the Changes panel
carries an empty-state line like the Messages tab beside it, and a change that
cannot yet be placed on the master clock shows `—` and sorts last instead of
`00:00:00.000`: a fake time in a time-sorted column reads as a measurement
rather than as an absence, which is the rule `message_panel.py` already states
for its own untimed records.

**Consequences:** `AnnotationExportWorker` and `AnnotationPanel` are gone, along
with the third copy of the marker CSV layout — `annotations.marker_rows()` and
`write_marker_rows()` are now the only definition, and the rows are resolved on
the UI thread so the export worker holds no reference to the store at all. The
three properties the removed worker's tests pinned are carried over in
`tests/test_changes_export.py`. Writers do **not** create a missing parent
directory: a path that is not there means a typo, and inventing the folder hides
it. The one exception is the retraining set, because `labeled-data/<video>/` is
part of the format rather than part of the path the user chose.

## 2026-09 · D-101 · A snapshot is a composed figure, never a widget grab

**Context.** "Export Snapshot" grabbed `_media_splitter` and `plot_pane`,
stacked the two pixmaps, and saved the result. On any display with a device
pixel ratio above 1 the file came out three quarters transparent: the canvas
was sized in device pixels while `QPainter.drawImage` places a captured image
at its *device-independent* size, so a 1986×966 export carried its content in
the top-left 993×744 and nothing anywhere else. The quarter that did land was
whatever had fitted on the monitor — an OSD elided to "Time: 00:0", a 3D label
cut at the pane edge, and thirty-nine of forty-two channel rows missing because
they were below the scroll fold.

**Decision.** The snapshot is composed, not captured. Each surface is
re-rendered offscreen at the resolution its own content justifies, and the
pieces are laid out into one opaque figure with a header, per-tile captions,
and a footer:

- **A camera** is rendered at the scale that reproduces its decoded frame's own
  pixels (`ui/snapshot_capture.py::_frame_render_scale`), then cropped to the
  frame rectangle so the tile carries no letterbox. Both the scale and the crop
  come from `VideoSurface.frame_geometry`, which is also what drew the frame
  and what the tracking overlay projects through, so the three cannot disagree.
- **The 3D pose** is re-projected into its tile through
  `Tracking3DCanvas.render_scene(painter, width, height)`. `paintEvent` is now a
  call to the same method at the widget's size: one painting authority, at two
  sizes, never two drawings (rule 15).
- **The channel stack** is rendered from `plot_pane.graphics_layout` — the
  widget that carries the full stack height — rather than the scroll area
  around it, so every visible row is exported.
- **Captions** carry the pane's own OSD text, flattened onto one line.
  `format_video_osd` stays the only place that decides how a frame number or a
  rate is written; the caption just has room the pane does not.
- **The subtitle's time** is written by `Transport.format_master_time`, added
  for this. The transport owns the displayed time mode and the epoch, so a
  figure exported while the window shows UTC says UTC. The first draft
  re-derived it from a `_t_epoch` `MainWindow` does not have, and `format_time`
  falls back to relative on a zero epoch — so the caption silently disagreed
  with the clock directly above it, which is the failure rule 15 exists to
  prevent.

**Both entry points capture before the file dialog.** Naming a file takes
seconds and a playing pane decodes many frames in that time, so the figure is
composed from the instant the user asked about, not from whatever the window
had drifted to. Where there is nothing to capture — no cameras, no channels, a
pane with no drawable surface — the export reports on the transport's status
line and writes nothing, rather than producing a file containing only a header
and a footer (rule 10: never block, always inform).

**Scaling is done by device pixel ratio, not by a painter transform.** Rendering
a widget into a `QImage` whose ratio is *s* runs that widget's real `paintEvent`
at *s*×. This is why a snapshot is sharper than the window rather than a
magnified copy of it. The ratio is reset to 1 on the way out: the figure works
in real pixels end to end, and mixing the two units is the original bug.

**The figure's width is negotiated, never assumed.** Tiles ask for a width from
their own aspect ratios; a tall channel stack argues it down through
`content_width_for`, because the stack is drawn whole and its height follows
from the width it is given. A forty-two-row session therefore produces a
narrower, taller page instead of a stack stretched to four times its on-screen
height — and never a cropped one. `_MIN_CONTENT_WIDTH` floors it so a long
stack cannot make an illegible page.

**Consequences.** `engine/export.py` no longer knows about snapshots;
`engine/snapshot.py` owns the figure and its layout, `ui/snapshot_capture.py`
owns the UI-thread capture, and `SnapshotWorker` takes a `SnapshotFigure`
instead of two images. Composition runs on the worker, because painting a
multi-camera figure costs well past the UI thread's budget (rule 3).
`VideoPane.video_size` is now a property delegating to `VideoSurface`, which had
been holding the same numbers: the pane's copy could only ever disagree with the
geometry the frame was actually drawn through. Export Snapshot with nothing
loaded reports through the transport status line rather than silently writing
nothing.

## 2026-09 · D-102 · A display array is C-contiguous before it leaves the decode thread

**Context.** Every frame of an ordinary 8-bit recording raised
`BufferError: memoryview: underlying buffer is not C-contiguous` inside
`VideoPane._on_frame_ready`. PyAV's `to_ndarray(format="rgb24")` returns a
*view* into the padded plane FFmpeg decoded into, so it is C-contiguous only
when the row happens to land on the alignment: 1440×1080 rgb24 rows are 4320
bytes and contiguous; 1290×720 rows are 3870 bytes inside a 3888-byte stride
and are not. `VideoSurface.set_frame` wraps the array with
`QImage(rgb.data, …)`, and `ndarray.data` refuses to export a buffer for a
strided view.

The exception escaped the slot, so nothing was painted, `time_pos` never
advanced, and `frame_presented` never fired — which also means `Seeker`
never settled. The pane looked frozen rather than broken.

**Every test fixture is 640×360.** That is a 1920-byte rgb24 row, aligned, and
therefore contiguous on every platform — which is why 1790 tests and six CI
matrix jobs stayed green through the whole of D-075 while real footage showed
nothing. A bug the fixtures *cannot* express is not a gap in the assertions; it
is a gap in the inputs.

**Decision.** `engine/display_pipeline.py::to_display_array` guarantees a
C-contiguous array, and says so in its docstring. The copy happens there, on
the decode thread, and costs ~0.24 ms for a 1290×720 frame; aligned footage
pays one flag read. It is *not* repeated in `set_frame`: the pane documents the
precondition and trusts the one producer, because a second copy in the pane
would put that cost on the UI thread (rule 3) and give the guarantee two owners
(rule 15).

`tests/test_display_pipeline.py` covers four padded sizes and two aligned ones,
end to end through the real `VideoSurface.set_frame`. It also asserts that the
padded sizes *are still padded* under the installed PyAV, so the regression
test cannot quietly become vacuous if a future release changes its alignment.

## 2026-09 · D-103 · The terminal names its sources, and says each thing once

**Context.** The application configured `logging` nowhere, so every record fell
through to the stdlib's last-resort handler: level WARNING, stderr, format
`"%(message)s"`. Launching from a shell produced bare lines with no way to tell
AvialSync reporting on itself from a dependency reporting on the user's data:

    UI thread blocked for 361 ms
    Units "Deg." can not be converted to a quantity. Using dimensionless instead

The first is `ui/ui_heartbeat.py` doing its job. The second is
`neo.io.proxyobjects`, once per channel carrying a unit string `quantities`
cannot parse — four identical lines for one fact about the recording.

**Decision.** `logging_setup.py::configure_logging`, called first in `main()`,
installs one named console handler that prefixes every line with its level and
logger, and drops records whose *formatted* message has already been seen.

Formatted, never the format string: keying on the template would collapse
"UI thread blocked for 361 ms" and "… 2031 ms" into one event, and those are
two stalls. The logger name is part of the key, so two libraries saying the
same words are both heard, and a record carrying a traceback is never dropped —
a repeat with an exception is the detail worth seeing twice. `AVIALSYNC_LOG_ALL`
restores every repeat and `AVIALSYNC_LOG_LEVEL` moves the threshold, because a
filter that drops records without an escape hatch makes a count unmeasurable.

**This is the terminal, and nothing else.** It is not a user-facing error path:
typed failures reach people through `ui/feedback/error_presenter.py` and source
quality problems through the per-source quality badge (rules 10 and 12).
Routing a unit-string warning to that badge, where it belongs, is a separate
change; this one stops the console lying about who said what.

## 2026-09 · D-104 · `Player.stop` is teardown; a reset uses `Player.reset`

**Context.** After clearing the session and dropping a new set of files,
pressing Space did nothing. Neither did clicking. The transport showed a
playing state and `MasterClock.state.playing` was `True` — the playhead simply
never moved, which is why it read as an unresponsive control rather than as a
crash.

`Player.start` is called exactly once, from `MainWindow.__init__`. `Player.stop`
halts the 60 Hz `QTimer` whose `_on_tick` is the only caller of
`MasterClock.advance`, and nothing ever restarts it. `reset_session` called
`stop`. So the first session reset ended playback for the rest of the process,
whatever was loaded afterwards. `WindowMutationTarget.clear_workspace` routes to
the same function, so an undo that cleared the workspace did it too.

Measured, before and after:

    at startup   : tick timer active = True
    after reset  : tick timer active = False
    after play   : tick timer active = False | clock.playing = True

**Decision.** Two methods, because there are two intentions.
`stop` stays teardown — one-way, for `closeEvent`, and its docstring now says
so. `reset` returns the playhead to paused and idle while the tick keeps
running, and is what `reset_session` calls.

`reset` also clears `_is_scrubbing`, which `stop` never did: a reset in the
middle of a slider drag stranded it true, and it gates `advance` exactly as
effectively as a stopped timer. `plot_pane`'s scrubbing flag is cleared with
it, since the two are set together everywhere else.

**Why no test caught it.** Every playback test either drove `_on_tick` directly
or never reset a session first, and driving the tick by hand reproduces nothing
when the defect *is* a stopped timer. The tests added with this decision run
the pane's own timer through `qtbot.waitUntil`, and were confirmed to fail
against the previous code.

## 2026-09 · D-105 · Declining a recovery offer never deletes the snapshot

**Context:** D-089 specified the launch-time bar as "offering Restore or Discard", and then only
half of it was built. `recovery.write_recovery` ran on every quit and `recovery.pending_recovery()`
implemented the is-this-worth-offering rule exactly as decided — but nothing in `src/` ever called
`pending_recovery`; the only callers were in `tests/test_hot_exit.py`. So for the whole life of the
feature the snapshot was written faithfully and was unreachable from the interface, and because the
payload nests the session under a `"state"` key it is not an `.avv` file either, so Open Session
could not read it. The half that shipped was the half that cannot lose data; the half that was
missing was the only half a user can see.

**Decision:** the bar is completed as D-089 describes, with one deliberate difference: there is no
Discard. The message offers **Restore**, and Dismiss declines it **without touching the snapshot**.

A Discard button deletes the only copy of work the user did not save, from a bar that appears
unbidden at launch, next to a Dismiss button, in the reading position where people click to make a
notification go away. The upside it buys is nothing: the snapshot is not a document, it is replaced
by the next quit's write in the ordinary way, and an emptied workspace clears it via
`is_empty_state`. So the button's only reachable outcome is the irreversible one.

**Alternatives rejected:** Discard as specified (above); clearing the snapshot on Dismiss without a
button, which is the same deletion with less warning; leaving the snapshot after a *successful*
Restore, which would re-offer work that is now live in the window and train the user to dismiss the
bar unread — the clear happens after the restore, never before, so a snapshot that cannot be
decoded is reported and kept rather than consumed.

**Consequences:** `Document.mark_dirty()` is new and exists for this one caller. Dirtiness is
otherwise derived from the command log, which cannot express a restore: a whole workspace comes back
without a single command being recorded, so the log is empty, the depth matches, and the document
would call itself clean while holding work that is in no file. `mark_saved` and `clear` both reset
it, so it cannot outlive the state that justified it. `NotificationStrip` grows one optional named
action, whose callback is replaced on every post so a message cannot inherit the previous message's
button. `tests/test_hot_exit.py` guards the wiring specifically — that constructing a window is what
makes the offer — because the defect this fixes was never a wrong rule, it was an uncalled function.
## 2026-09 · D-106 · A theme reaches every surface, including the ones Qt does not repaint

**Context:** the appearance menu moved palette roles and stopped there. Three
kinds of surface never heard about it, and each had failed differently.

*pyqtgraph canvases.* `PlotPane._apply_palette` set `pg.setConfigOption` for
background and foreground on every palette change. Those globals are read when
an item is *constructed* and never consulted again — measured: flipping both
options left a live view's background on `#ffffff` and its axis pens on
`#000000`. So the graph background, the tick numbers and the axis titles all sat
on whichever theme was current when the rows happened to be built.
`SyncEvidenceView` was worse: it built a `PlotWidget` and never mentioned the
palette at all, inheriting whichever global the last-constructed plot pane left
behind.

*Graphics items.* A pen handed to an `InfiniteLine` or a curve is a literal from
that moment on. The playhead was `mkPen("y")` — a yellow chosen against a dark
canvas that washed out on a white one. Channel traces came from a four-colour
literal list tuned for a light canvas, the coverage wash was white at alpha 15
(invisible on light), and the A/B pins and gap markers were hardcoded green and
red that matched nothing else in the application.

*Self-painting widgets.* `Tracking3DCanvas` filled with `Qt.GlobalColor.white`
whatever the theme said, then drew literal greys on top tuned for that one
surface, and did not repaint on a palette change at all.

Two further causes were found by measurement rather than by reading. Applying
*any* stylesheet to a widget hands it to Qt's stylesheet style, which resolves
every property the sheet does not mention from the style's defaults instead of
from the application palette: a label carrying only `font-weight: bold;`
resolves `WindowText` to `#000000` and renders black ink under a dark palette,
while the plain label beside it follows. Every bold heading in the sidebar and
the readout panel was built that way. And the System preference inferred the
platform's appearance from `Window` lightness, which is wrong under any style
whose palette does not track the desktop.

**Decision:** `ui/theme.py` is the single authority for what a colour means,
including the plot canvas (`plot_colors`, `playhead_color`, `trace_color`,
`coverage_color`) and achromatic structure (`neutral_on_canvas`). It imports no
pyqtgraph. `ui/plot_theme.py` is the application step: it walks a live
`GraphicsView`'s scene and re-pens background, axis lines, tick text and axis
titles, and it builds the overlay pens. Config options are still set, for what
pyqtgraph constructs internally, but nothing depends on them any more.

Structural marks are stated as a *weight* — how far from the canvas toward its
opposite — never as a literal grey. A literal grey is a fixed distance from
white and an arbitrary one from anything else, which is exactly how a faint grid
rule became the brightest mark in the 3D view once its canvas stopped being
forced white.

The playhead is achromatic. Every colour this application gives a trace, a lane
or a marker carries a hue, so neutral is the one choice that cannot collide with
a data colour however many channels are loaded, and it takes the strongest
contrast against the canvas while it is there.

Emphasis goes through `theme.set_bold`, never
`setStyleSheet("font-weight: bold;")`. Where a stylesheet is genuinely
unavoidable — `text-align` on a push button has no palette-safe equivalent — the
sheet names its colour too and goes through `follow_palette`.

System appearance is read from `QStyleHints.colorScheme()` and followed through
`colorSchemeChanged`, falling back to palette lightness only where the platform
answers `Unknown` (the offscreen plugin, and anything before Qt 6.5). An
explicit Dark or Light also calls `setColorScheme`, because the Windows and
macOS styles draw scrollbars, check indicators, combo popups and the window
frame from native theme data that ignores palette roles.

**Alternatives rejected:** a global `QSS` (it wraps Qt's native style and can
alter control metrics and interaction — the standing prohibition, unchanged);
re-creating plot rows on a theme change (throws away view state, which a theme
may not touch); giving the plot its own colour table (a second authority, which
D-092 exists to prevent); leaving `setColorScheme` alone and accepting light
scrollbars on a dark palette (that *is* the reported bug, seen from outside).

**Consequences:** `setColorScheme` replaces the application palette
*synchronously* and emits `paletteChanged` from inside itself, so it runs under
the existing `_applying_palette` guard and before our own surfaces go on; the
pristine platform palette is captured before it, or the platform accent would be
read from Qt's dark palette on a first launch into Dark. It is inert under the
offscreen plugin, which is why the lightness fallback is load-bearing rather
than dead code and why CI stays deterministic.

Any new pyqtgraph view must call `apply_canvas_palette` and repaint on
`PaletteChange`; any new self-painting widget must `update()` on it. Neither is
something Qt will do for you, and neither fails loudly — it just leaves a
surface on last month's theme. `tests/test_theme_switching.py` asserts these as
properties (contrast against the surface, change across a switch, relationships
between marks), never as hex literals: a test that pins a literal has to be
edited every time the palette moves and proves nothing about legibility.

The one deliberate exception is text drawn over video — the pane's name badge,
the OSD, and the "No Footage" placeholder. Those sit on decoded frames, not on a
theme surface, so they stay white on a dark scrim in every appearance. A video
frame does not get lighter because the application did.

**Returning to System hands the palette back, it does not re-apply one.** A
``QPalette`` carries a resolve mask of the roles that were set explicitly, and
``QApplication.setPalette`` overrides exactly those. The consequence is that
once *any* explicit palette has been applied, Qt stops re-deriving
``app.palette()`` from the platform theme — permanently, for the life of the
process. Capturing ``app.palette()` at that point and re-applying it as "the
system palette" therefore re-applies the *outgoing* appearance: Dark→System and
Light→System both left the window exactly as it was, while a fresh launch into
System was correct because nothing had overridden the palette yet. Measured on a
dark desktop, after an explicit Light, ``app.palette()`` still answered
``#f5f5f5`` and ``setColorScheme(Unknown)`` did not move it — the scheme flipped
back to Dark while the palette stayed light. The System branch therefore applies
a *default-constructed* ``QPalette``: an empty resolve mask means "I override
nothing", Qt resolves from the platform again, and it keeps tracking a later
desktop switch. Only after that is the capture refreshed, so what
``_system_palettes`` holds is the platform's and not our own.

**A pane boundary is marked along its whole length.** Qt's splitter handle is
not faint, it is short: measured on a 600 px boundary, the style's centre grip
reaches a lightness contrast of 0.31 against the window on Dark and 0.22 on
Light — plenty — but marks 12 and 6 columns respectively, a ~16 px speck in the
middle of an edge as wide as the window. That is why the workspace read as
having no separators at all. ``ui/splitter.py`` paints a quieter rule across
100 % of the handle instead, trading intensity for extent, and brightens it
under the pointer. It paints *inside* the handle Qt already lays out: handle
width, hit area, drag behaviour and pane geometry are untouched, and a test
asserts that against a plain ``QSplitter``. This is not the banned application
stylesheet — that is banned because it wraps Qt's style engine and can move
control metrics, which drawing inside an existing handle cannot.

**The test suite writes no real settings.** Thirteen places in the application
construct ``QSettings("AvialSync", "AvialSync")``, so an unsandboxed run edits
the developer's own installed copy. This was not theoretical: a run that
exercised the appearance menu left ``theme/preference = light`` behind, and the
next genuine launch came up light on a dark desktop — indistinguishable, from
the outside, from the theme bug this work was fixing. ``tests/conftest.py``
moves storage to an ini file under a temporary directory for the whole process,
in ``pytest_configure`` rather than a fixture because collection imports test
modules and an import is early enough to construct a ``QSettings``. Per-module
``monkeypatch`` of ``QSettings`` only ever covered the module somebody
remembered.

## 2026-09 · D-107 · One job registry, one message queue, and enablement before the click

**Context:** Phase 7 built five feedback surfaces — `JobManager`, the activity area, the jobs
panel, the notification strip, the typed error presenter — and wired the *new* subsystems onto
them. The pre-Phase-7 subsystems were never migrated, so the application shipped two of almost
everything, and every seam between them was visible to the user. A UX audit of `main` found eight
symptoms, which are one defect with eight faces: **a surface that exists is not a surface that is
used, and nothing tested that it was.**

- **Two job systems.** `ui/job_manager.py` says registering there is "the only supported way to
  start background work in this application". It was not. The four exports, the CSV import, the
  proxy builder, and the video probes each kept their own `dict[QThread, object]` on the window.
  The Tasks panel therefore listed four of the nine things the application could be doing; the
  activity area's Cancel reached two, because only the import and the proxy ever set
  `_active_cancel`; and the stall watchdog — the thing that separates "slow" from "stuck" — saw
  none of the unregistered ones. A wedged `ffmpeg` on a network share was the original reason
  `JobManager` exists, and an export is exactly where one wedges.
- **The status line contradicted itself.** `_on_jobs_changed` writes "Ready" whenever the manager
  empties. Saving a session while an export ran therefore wiped the export's own status text, and
  the export became invisible while still running.
- **The Tasks panel went stale.** The same function refreshed the panel only on the branch where a
  job was running; the "nothing running" branch returned first. The last job to finish stayed
  listed until some later job happened to start.
- **Nineteen message boxes.** BLUEPRINT.md has listed "no `QProgressDialog` and no `QMessageBox`
  outside the presenter" as a Phase 7 exit criterion since the phase was written. Only the first
  half was ever enforced by a test. The second half drifted to nineteen call sites across five
  modules while the suite stayed green — four of them announcing *success* in a modal, for work the
  user had already been told was running. Four adjacent File-menu items used three different
  dialects.
- **One notification slot.** The strip held exactly one message and replaced it unconditionally. An
  unread failure was evicted by whatever succeeded next — contradicting the strip's own docstring —
  and the recovery offer, which is posted once at startup from the only call site that exists, was
  evicted by any plugin error or autoload notice landing behind it, taking the sole in-session route
  back to the user's unsaved work with it.
- **Nothing was ever disabled.** Of forty-six actions, two called `setEnabled`: a menu placeholder
  and a locked overlay. Commands stayed live whatever was loaded and answered a click they could not
  honour with a modal saying so. Undo and Redo already did this properly, following the document's
  own history, so the pattern was in the codebase and unused everywhere else.
- **The accessibility sweep ran once, on an empty window.** `apply_accessibility` was called from
  `MainWindow.__init__`, where there are by definition no video panes, plot rows, source entries or
  quality badges — the application starts empty. Eleven dialog classes were never swept at all. The
  test that should have caught it asserted `apply_accessibility(window) == 0` against a freshly
  built empty window, which is true whether the sweep works or not.
- **Two thirds translatable.** `translatable_ratio` read 67.6 % against a 60 % gate, and 52 of the
  59 unwrapped literals were in one file: the entire menu bar, plus the five inspector tab names.

**Decision:** the second copy of each thing is deleted rather than improved, and each deletion is
pinned by a test that fails if it comes back.

1. **Every background job goes through `MainWindow._run_job`.** The four export registries and
   `_quit_legacy_jobs`'s sweep of them are gone; the import, proxy and video-probe workers are
   registered too. Three files may still construct a `QThread` directly and each is named with its
   reason in `tests/test_feedback_surface.py::_UNMANAGED_THREAD_FILES`: `ui/video_pane.py`, whose
   decode thread is not a job but a per-pane resource with no completion; and `ui/sync_wizard.py`
   and `demo.py`, whose workers are owned by a modal the user explicitly opened and which is its own
   progress and cancel surface — the case AGENTS rule 11 permits.
2. **`QMessageBox` is banned outside `ui/feedback/`,** which is the boundary the exit criterion
   meant. `ui/feedback/text_dialog.py` is new: one scrolling, selectable, copyable dialog for text
   the user asked to see, replacing five ad-hoc boxes (Show details, Diagnostics, About, the
   citation, the missing import report) that differed in whether they could scroll and whether they
   could be copied. `ExportError` joins `core/errors.py` with a presenter entry, so a worker's raw
   text lands behind "Show details" instead of in the message.
3. **The notification strip is a queue.** Two rules: a sticky message is never displaced, and a
   transient success never holds up a failure. The waiting count is shown beside the message, so a
   queue is never a silent one.
4. **Enablement is derived, like every other property of an action.** `_require` pairs an action
   with the question that answers its availability and the reason it is unavailable; the reason
   becomes the tooltip while it is greyed, because greying alone moves the dead end earlier rather
   than removing it. One refresh pass runs on the events that change what is loaded, and again on
   `aboutToShow`, so a command reached by shortcut or through the palette is as correct as one
   reached by opening a menu.
5. **The accessibility sweep runs whenever widgets appear** — on every source change, and on `Show`
   for any dialog, through one event filter installed on the application. `derive_name` also
   learned to name a scroll bar from its orientation, which the new dialog test found unnamed
   everywhere a name had not been written by hand.

**Alternatives rejected:** aggregating the legacy registries into the Tasks panel alongside
`JobManager`, which is a second source of truth for the thing rule 15 exists to prevent; a
"are you sure?" confirmation in front of Delete Layout, where an Undo offer on the strip is both
reversible and non-blocking; sweeping accessibility from each dialog's constructor, which is eleven
call sites and no coverage of the twelfth; `pytest-xdist` for CI speed, rejected because the suite
contains real timing assertions and parallel workers on a shared runner turn those into flakes —
slow CI beats flaky CI.

**Consequences:** the Tasks panel now lists every job, including short ones like the A/B region
statistics, which is noisier and true. Exports are cancellable and stall-detected for the first
time. Four adjacent File-menu items report identically. `settings_report()` grows a second section
listing every stored key the schema does not declare — window geometry, splitters, recent files,
shortcut overrides, workspaces — because the state causing a reported behaviour is more likely to be
the remembered state nobody declared than the preference somebody did. `translatable_ratio` reads
100 % of extractable literals, and its test now gates on the real number rather than a floor beneath
it; f-strings remain unextractable by `lupdate` and are excluded by construction, so 100 % means
"every literal that could be wrapped is", not "fully translated".

CI runs the fixture determinism check once on Linux rather than on all three platforms as
release.yml already did, and starts its three job groups together instead of queueing them behind
lint. Benchmarks were already excluded by `--ignore=tests/benchmarks`; that is now pinned from both
ends, with a test that also fails if a `test_bench_*.py` appears outside `tests/benchmarks`.

**Amended — the matrix trim is reverted.** This decision originally also dropped CI from six matrix
jobs to four, excluding Python 3.11 on macOS and Windows, on the reasoning that a pure-Python
version difference does not depend on the operating system. Both halves of that were wrong, and the
first run under the new configuration is what showed it.

*It bought nothing.* Matrix jobs are concurrent: on run #188 all six jobs started within five
seconds of each other and the run took 6m17s, bounded entirely by the slowest (Windows, 6m13s).
Excluding two saved runner minutes — free on a public repository — and no wall-clock time, which is
the only thing the change was made to save. The real savings came from the other two edits, and one
of them is visible in that same run: the docs job finished at 12:09:53 while lint ran until
12:10:15, which under the old `needs:` ordering it could not have started.

*It dropped exactly the wrong two.* `release.yml` builds the PyInstaller bundle for every platform
on **3.11**, so 3.11 is the interpreter inside every shipped `.exe`, `.dmg` and `.AppImage`. The
excluded combinations were the shipping runtime on macOS and Windows — the last place to leave
untested on push. `test_ci_tests_the_interpreter_the_installers_ship` now reads the bundle job's own
Python version and asserts CI covers it on every platform, so the two files cannot drift apart
again.

The general lesson is the one this whole decision is about: **a saving that was not measured is a
guess**, and this one was made in the same change that added tests specifically because written
rules without measurement had been drifting for a whole phase.

---

## 2026-09 · D-108 · The evidence decides the model, and the record says how it was made

**Context:** A real fit reached the accept button reading *"9405 matched, 36233 rejected · offset
−150158.117391 s · drift 3347826.087 ppm · RMS 0.000 ms · worst 0.000 ms"*, with the evidence plot
beside it drawing a flat band at zero and the prose under it saying the residuals were scattered
evenly with no remaining trend. Every statement was true. Every gate was green. The offset was 41
hours and the rate was four decades outside anything a crystal can do.

That is not a bug in one function. It is what a residual plot *is*: residuals are conditional on
the pairing, so they measure how tightly the matched pairs agree and are structurally silent about
whether those are the right pairs. A degenerate match — two regular grids commensurating at a
wrong rate — lands a minority of points exactly and therefore reports a **smaller** residual than
the correct alignment would. Precision was being checked; correctness was not being checked at
all.

**Decision.** Five things, none of which may be reversed by making the acceptance test simpler.

1. **Acceptance tests the matching, not only its residuals.** `SyncProposal.acceptable` requires a
   match *rate* (`MIN_MATCH_RATE`), an ambiguity margin, and a plausible rate, alongside the
   residual bound. `SyncFit` carries per-side counts because a rate is not recoverable from
   `rejected_count`, which sums both sides.

2. **The ambiguity margin is scored against the tolerance, never against zero.** The guard this
   replaced fired only when a rival had an identical pair count *and* an RMS at or below 1e-9 —
   a bit-exact fit — so on measured data it never fired at all, leaving the one failure a residual
   plot cannot show with no guard whatsoever. Two exact fits differ by float noise, and 1e-17
   against 2e-17 is a doubling; materiality is measured against the tolerance that judged the
   matching.

3. **A plausible rate is a search constraint, not a post-hoc check** — a wrong-scale local optimum
   can match a *longer* run of events than the truth (27 pairs at 0.93 against 40 at 1.0) and
   would otherwise win on count before anything looked at the rate. And a rate is only implausible
   where it is *identifiable*: `alignment.drift_is_identifiable` judges the divergence a rate
   implies against **the fit's own residual scatter**, not against the matching tolerance. The
   tolerance is a quarter of the pulse interval, so a 1 Hz sync train sets it to 250 ms and would
   discard a genuine 60 ppm over twenty minutes — 72 ms of real divergence against residuals in
   microseconds.

4. **The model comes from the evidence and the span, never from a dropdown.** `core/alignment.py`
   holds the ladder — exact, piecewise, affine, shift, unvalidated — and `core/triggers.py` holds
   what decides it: **which way the wire ran.** A camera strobe is evidence that frames *happened*
   and licenses pairing pulse *i* with frame *i*; an external trigger records only that they were
   requested, and a frame the camera dropped looks exactly like one it kept. Counts agreeing does
   not rescue a trigger train — a drop plus a duplicate agree too — so
   `Reconciliation.exact_mapping_is_safe` is False for one however well the counts match. The
   wizard still offers a manual override, and "Automatic" is the default.

5. **A mapping records how it was made.** A hand-typed offset and a three-event fit with perfect
   residuals are the same six floats, and the wizard's manual fallback exploited exactly that: it
   declared `matched_count=3` and `max_residual=0.0` purely to clear an acceptance gate, and those
   numbers were persisted and read back as "aligned to X ± 0.0 ms from 3 events" — the most
   confident sentence the reader could produce, about the one mapping that measured nothing.
   `AlignmentMethod` travels with the fit and into the session (schema v9), and
   `SyncProposal.applicable` is deliberately **not** `acceptable`: a typed number is applicable
   because a person chose it and can never be acceptable, because it has no evidence to be
   acceptable on. Collapsing those two questions is how the fabrication happened.

**Also settled, and not to be re-litigated:**

- **One session zero, after NWB** (`core/session_time.py`). A source carrying wall-clock time is
  *placed* against the reference through its own `TimeMap` — nothing is rewritten. Declared once
  and never moved, including by a source that turns out to start earlier; that one goes before
  zero, where it truly is. A reference that shifted whenever an earlier file arrived would
  renumber every timestamp the user had already written down.
- **Accepted evidence goes stale.** A mapping change supersedes the provenance it contradicts,
  annotating the record rather than dropping it, so what the alignment *was* stays legible.
- **Trigger evidence is a third plugin kind** (`TriggerSource`), because it answers a different
  question from a loader: not what was recorded but when things happened, and what those instants
  are evidence *of*. `suggest_trains` never proposes `frame_strobe` — that is a fact about wiring
  a file cannot describe, and it is the single decision that must not be made for the user.

**Alternatives rejected.** Widening the residual tolerance (it was already 250 ms on a 1 Hz train,
which is the disease); refusing every uniform pulse train outright (it is most rigs, and maximum
overlap is the principled tiebreak every implementation of this uses); clamping an implausible rate
rather than naming it (the number *is* the diagnosis — a unit or sample-index mismatch, or dense
samples used where per-event timestamps are needed).

**The generalisable lesson**, which is D-107's restated for a different subsystem: **a plot that
can only show the quality of an answer cannot tell you the answer is to the wrong question.** The
accept button is now gated on the correspondence panel's question — are these the right pairs —
and the residual panel is what it always was, a measure of precision once correctness is settled.

---

## 2026-09 · D-109 · A source's placement and its hand correction are two numbers, and the timeline is derived

Reported as "the time aligning options push things too much in time or make them disappear instead
of moving them around". Entering a number in a sidebar offset field sent the master timeline tens
of thousands of seconds out and left the video panes on the "No Footage" placeholder. Five defects
sat in that one path, and four of them are the same mistake: **a quantity with two meanings carried
in one number, with no conversion at the seam.**

**Two domains, named.** A source's `TimeMap` offset is `MainWindow.base_offset(source_id)` — what
placed it against the session zero, D-088's NWB reference, near 1.77e9 for anything carrying
wall-clock time — **plus** the hand correction the sidebar shows. `effective_offset()` and
`user_offset()` are the only conversions, and `_source_base_offsets` is the only record of a
placement. The sidebar, `_recorded_mappings` and every undo command are in the residual domain; the
panes, the readers, `_video_time_mappings`, a saved session's `offset` and a fit's are in the whole-
mapping domain.

The placement previously lived as a local inside `set_video_coverage`. Nothing downstream knew a
camera had been moved 1.77e9 s to reach master zero: the pane's own `TimeMap` never received it, so
it decoded master zero against frames stamped 1.77e9 and showed no footage anywhere in the visible
range, and the first hand nudge overwrote the whole mapping with the nudge. On the time-series side
the placement was handed to a spin box ranged at a day, which clamped it to 86400 s in silence and
then saved the clamp — the exact corruption D-026 exists to forbid, still live because the guard
was written against the control's range rather than against what the control was being asked to
hold.

**The timeline is derived, not accumulated.** `_update_bounds(t0, t1)` folded each span into the
running bounds, so the master timeline could only ever grow. Moving a source back left the session
as long as the widest position it had passed through, and nothing in the UI could shrink it again.
`_recompute_bounds()` unions the spans registered in the overview strip — which already keys one
per source and drops the ones that go away — so the strip is the single authority (rule 15) and
"put it back" works. Two obligations come with that: register coverage *before* recomputing, and
clear a span when its source is removed.

**Controls commit decisions, not keystrokes.** The offset and drift spin boxes tracked the
keyboard, so typing `86400` applied 8, 86, 864, 8640 and 86400 — five complete re-alignments, of
which the accumulating bounds kept the widest forever. `setKeyboardTracking(False)` leaves every
gesture that means "I have decided" (Return, Tab, focus loss, arrows, step buttons) and drops the
digits in between. This is general: **a control wired to expensive, stateful work must not fire
mid-gesture.**

**Moving a source redraws it.** A video offset change ended in `clock.play(); clock.pause()`, which
notifies no subscriber, so the pane kept the frame chosen under the old mapping and the edit looked
like it had not taken. It seeks the clock's current time instead, as the drift path always did.

**Never silently substitute.** `sidebar._show_value` widens a spin box's range rather than clamping
into it. The declared range is the right one to *type* in; a value arriving from a restored session
or an accepted fit is shown as it is. A control that cannot express a value must not report its own
limit as the user's answer (D-026).

**Alternatives rejected.** Widening `_OFFSET_LIMIT_S` to hold an epoch — a ±2e9 range at six
decimals cannot express a 4 ms nudge usably, and it would put the placement back into a number the
user edits. Keeping the running union and subtracting on change — the union has no memory of which
span belonged to whom, which is why it could not shrink. Debouncing the spin boxes on a timer — a
timer makes the commit point unpredictable rather than principled, and Qt already has the
principled one.

**The generalisable lesson.** **A number whose meaning depends on where it came from needs the
conversion at the seam, or every call site becomes the seam.** Four of these five defects were
call sites that had quietly chosen the wrong domain, and none of them looked wrong in isolation.

---

## 2026-09 · D-110 · A loader declares where its zero is, and placement is derived

An AOL session opened with about **−34526 s** already in every camera's offset field. That number
is not a correction, it is a coordinate: 34526.312 s is 09:35:26, and the session deliberately puts
video, encoder, EKS and ROI exports on one seconds-since-midnight axis so four unrelated formats
share a reference. Nothing was mis-aligned *between* the sources — they agree to ~0.2 s, which is
why "the encoder was recorded the same day as the videos" is exactly right. What was wrong is that
the shared axis started nine hours before the recording, and the nine hours were parked in the
control the user nudges by hand.

**The model.** Every timestamp is seconds since *some* instant. A source declares which instant, as
a Unix epoch, and that is the only timing question it answers:

    offset = session_zero − source_epoch

`core/session_time.py` holds it — `source_epoch_for`, `unix_start`, `placement_offset` — and one
expression covers every time base this application meets: a container counting from its own first
frame declares that frame's instant; a MATLAB log counting from midnight declares that midnight; an
`epoch_ms` CSV declares `0.0`, or declares nothing and is recognised by the existing four-decade
magnitude guess; a file with no knowable instant declares nothing and keeps its own zero, which is
the honest answer and the previous behaviour.

**A declaration is always absolute**, because 34526 is equally a time of day and a nine-hour
elapsed time and no threshold can separate them — `ABSOLUTE_EPOCH_FLOOR`'s docstring said so before
this entry existed. A loader that knows the date does not have to guess; declaring is how it tells
anyone else.

**It is a `SessionItem` field, never a `config` key.** Config is hashed into the sidecar cache key,
so a placement in config can invalidate the samples underneath it — re-placing a recording is a
mapping change and must stay one (architecture rule 8). `label` and `coverage_group` are fields for
the same reason.

**One session zero.** There were two: `_session_start_time` (NWB, drove placement) and
`_session_anchor_epoch` (AOL, written straight into `transport.set_t_epoch`). The AOL path fed only
the second, so the clock read correct wall time while the placement machinery believed the session
had no wall clock at all — and every AOL source therefore carried its own 34526 s by hand. The drop
path now adopts through `adopt_session_start`, and `SessionLayout.session_epoch` lets the session
declare master zero explicitly rather than have it derived from whichever probe finished first.
`anchor_epoch` keeps its own meaning (what session-relative timestamps are measured from) and the
two are commonly different.

**Result.** An AOL session opens at master zero with 0.000 s in every offset field, the transport
reads 09:35:26 UTC because the epoch is known, and the encoder sits 0.23 s before the cameras —
where it truly starts. The offset control is free for what it is for: a few-frame nudge.

**Alternatives rejected.** A method on the source ABCs (`source_epoch()`) — it breaks every existing
third-party plugin for no gain the `SessionItem` field does not already give, and a session-supplied
item has no loader instance to ask at scan time. Lowering `ABSOLUTE_EPOCH_FLOOR` to catch
seconds-since-midnight — the two populations overlap completely, so it would misplace any recording
longer than 1.16 days and guess wrong on any shorter one. Keeping `config["offset"]` and adding the
declaration beside it — two authorities for one placement, and they would double-count.

**Cost, taken deliberately.** Removing `config["offset"]` from AOL video and 2D-pose items changes
their cache key, so those sidecars rebuild once. Video frame-time caches key on path/size/mtime only
and are unaffected.

**The generalisable lesson.** **Ask a source what it knows, not what it should do.** A loader can
answer "my timestamps count from this instant" from the file in front of it; it cannot answer "what
offset should I have" without knowing about every other source in the session. The first question
composes and the second does not, and the −34526 was what the second question looked like once six
loaders had each answered it separately.

---

## 2026-09 · D-111 · A negative answer is cached as firmly as a positive one

Four performance budgets were over — two plot-pane zooms, a pyramid window refresh, and the sync
fit preview — and had been for long enough to read as the cost of the feature. They were not. Three
of the four were one bug, and it was not in any of the code they measure.

**`system_accent` forked a process on every call, on the default Mac.** It reads the user's accent
colour with `defaults read -g AppleAccentColor` and memoised the result — but only on success. That
key does not exist until someone picks a colour in System Settings, so on a stock machine the read
raised, the `except` fell through to the palette, and **nothing was cached**. The next call forked
again. `evidence_color` and the transport's painter both call it, so a 128-row zoom spawned 2
processes per frame: `fork`+`exec`+`poll` was 45 % of the callback, and removing it alone took the
zoom from 2.216 s to 0.997 s over 40 iterations and put three budgets back under their ceilings.

The rule, stated generally: **a cache that stores only successes is not a cache, it is a retry
loop.** "The user has no explicit accent" is a real answer and the common one; it deserved a memo
of its own. `_macos_accent_probed` is that memo, cleared by the same two appearance-change handlers
that clear the colour — and one of those handlers assigned both names without a `global`, which
would have made them locals and invalidated nothing.

**`_fit_affine` ran an SVD to fit a straight line.** `np.polyfit(x, y, 1)` builds a Vandermonde
matrix and calls `lstsq` for two numbers, and the lag search evaluates it once per candidate —
about 570 times per preview, a quarter of the fit's cost. The closed form is exact to 1.3e-15 in
slope against polyfit, four orders tighter than the 1e-5 ppm the fit's own tests assert. Centring
about the mean before the solve is what makes it safe rather than the textbook trap: matched event
times are large and closely spaced, so `sum(x*x)` squares away the mantissa where `sum(dx*dx)` does
not. It also fixes a real defect — coincident events gave polyfit a rank-deficient system, a
`RankWarning`, and a **NaN slope that propagated into a TimeMap**; that case now returns unit rate.

**Not raising a budget.** Every number in BLUEPRINT.md's table stands untouched. A budget that is
adjusted to fit the code it governs has stopped being a budget, and three of these four were
measuring a subprocess rather than the work they name.

**The generalisable lesson.** **A budget that has been over for a long time is evidence about the
code, not about the budget.** These were read as the irreducible cost of 128 linked ViewBoxes —
the benchmark's own docstring says as much — and the profile disagreed in the first thirty seconds.
Profile before believing a ceiling is inherent.

---

## 2026-09 · D-112 · A hand-placed 3D marker is triangulated through a calibration the session names

**What.** Add 3D Marker (Edit menu, and a button beside Fix Tracker) asks for a name, then takes one
click per camera on the current frame, triangulates the clicks with the rig's calibration, and shows
the result in every pane and in the 3D view as a hollow ring, never a filled dot, so it cannot be
read as the model's output. It is then a regular point: Fix Tracker drags it (re-triangulated on
release, one undo step), and with Fix Tracker off the pane's context menu deletes it from every view.
Add, move, and delete are one `SetCustomMarkerCommand` carrying whole before/after markers, so undo
restores the 3D position without re-solving.

**Calibration is named, not copied.** `pose-3d/calibration_ref.txt` lists the videos and one path to
a `calibration.toml`, which is how a lab with one rig and many experiments keeps one calibration:
the ref file is copied between experiment folders, the `.toml` stays where it is. When nothing is
found, the user chooses Import (writes the ref file pointing at a `.toml` they pick) or Compute.

**Compute fits the cameras from the session's own data.** anipose triangulated the 3D pose from each
camera's 2D tracking, so the pairs to recover each camera are already on disk. A DLT gives the
starting point and a robust least-squares fit refines a zero-skew pinhole, the model OpenCV (and so
anipose) reads. On the reference session this reprojects at 4–7 px, and re-triangulating the 2D
tracking with it lands within a median 0.5 (p90 1.4) of anipose's own 3D, in its units. **The
intrinsics it writes are not physical**: a few centimetres of animal seen from tens of centimetres
do not separate focal length from principal point, and a fitted distortion term only made the
solution wander, so none is fitted. `metadata.fitted_by = "avialsync"` records this. An imported
calibration keeps its full distortion model; fisheye is refused, not approximated.

**Storage follows D-099.** The clicks are the authority, in a DLC-layout
`<Camera>_eks.custom_markers.csv` beside each camera's 2D pose file; the triangulated result is
derived, in an anipose-layout `_eks.custom_markers.csv` beside the 3D file. Both are written from the
mutation funnel (`WindowMutationTarget.set_custom_marker`), never from store observers, and neither
pose file is ever opened for writing.

**One frame only, for now.** A marker exists on the frame it was placed on. Carrying markers across
frames, with values between keyframes interpolated from the encoder, is the next step and is why the
store is keyed by `(name, frame)` rather than by name.


**Reprojection (3D → 2D).** The 3D pane's header carries a toggle bound to the `tracking.reprojection`
overlay's own View-menu action (rule 15): on, every 3D point on screen -- anipose's and the
hand-placed ones -- is projected into each camera through the calibration and drawn as a cross, a
third glyph beside the dot and the ring. Switching it on without a calibration asks the same
Import / Compute question as Add 3D Marker; declining switches it back off. Checked against the
lab's real `calibration.toml`: it reprojects the anipose 3D onto the 2D tracking at 10.4 / 5.4 /
4.7 px (Face / Front / Side) against the fit's 7.4 / 4.1 / 4.1, and triangulating Face+Front with
each lands 0.69 vs 0.81 (median) from anipose's 3D -- while the fitted FaceCam sits three times too
close with a third of the focal length. That is the depth/focal ambiguity stated above, measured:
use a fitted file for projecting and triangulating, never for camera geometry. The real file also
shows a side video split into two 540-px cameras (`SideCam`, `MirrorSideCam`); cameras are matched
to videos by name, so the mirror half is simply not drawn.

---

## 2026-09 · D-113 · A running wheel is declared, fitted from a few clicked bars, and checked, never assumed

**What.** Edit → Add Wheel… asks for a name, the number of bars on the whole wheel, the 3D units,
an optional radius and the encoder channel; the user then clicks both ends of two or three
neighbouring bars in every camera that sees them, on one frame. The rest of the wheel is generated
from those clicks and drawn in every camera and the 3D view, turned from frame to frame by the
encoder. It replaces the riding-the-wheel code that shipped with D-112, which treated *every*
hand-placed marker as bolted to a wheel, took the axle from the least-spread direction of the
marker cloud, the direction from marker names ending in `L`/`R`, and the encoder from a hardcoded
`encoder_angle` among the plotted channels. D-112's "one frame only" is true again for markers.

**The bar count is an input, because the radius is not measurable from neighbours.** Two or three
neighbouring bars span a short arc: on a 10 cm wheel with bars 10° apart they bow ~1.5 mm off a
straight line, about the click error, so a radius from their curvature is off by tens of percent.
With the count N, the gap between neighbours gives `r = gap / (2 sin(π/N))`, which the same error
moves by a few percent. On the synthetic rig (`tests/wheel_fixture.py`) three bars recover the
radius within 1 % and reproject at 0.4 px. The old eigenvector axle fails exactly here: for three
neighbouring bars the least spread is *radial*, not along the axle, and the wheel spins about the
wrong axis.

**The fit.** Each bar's two ends are triangulated; the axle is the mean of the bar directions (all
parallel to it), the width their mean length; the centre is found in the plane across the axle with
the radius from the gap (or the typed one). Two bars fit two mirrored wheels: both are refined, the
better reprojection wins, and when the costs are within 1.5× the one farther from the cameras is
taken — the bars a camera sees face it. Flip picks the other. The refinement is in **pixels**: one
least-squares over pose, centre, radius and width so every generated end lands on its click in
every camera (robust loss, 3 px scale). A bar clicked end-first the other way round is refused by
name, since it would cancel the axle out of the mean. A typed radius is used only with declared
units — anipose records none, and a radius in cm against a calibration in mm is a wheel a tenth the
size — and the radius the clicks imply is reported beside it.

**Turning.** `turn = sign · ratio · (angle(frame) − angle(reference frame))`, both read at the
**presentation time of the frame on screen** (rule 6), through the encoder's **live** plot-row
`TimeMap`, so re-aligning the encoder moves the wheel with it and the reference frame stays at zero.
Without an encoder, or where it has no reading, the wheel is not drawn off its own frame rather than
drawn somewhere invented.

**The direction is measured, not assumed.** A click on any bar end, in one camera, on another frame
is a check. Bars are identical, so a check fixes the turn only modulo one bar gap, and is
*informative* only once the encoder has moved at least a gap. Two informative checks within a sixth
of a gap, with the other sign clearly worse, set `measured`; until then the panel says "assumed".
The ratio is typed (1 for an encoder on the axle) and a typed direction clears `measured`.

**Seen as a model.** Bars are thin neutral lines — a shape nothing else on a frame uses (dots are
tracking, rings are markers, crosses are reprojection; rule 17) — under the tracking, with bar 0
ticked so a turn can be followed. Two layers: `tracking.wheel` (on) and `tracking.wheel_hidden`
(bars behind the plate, off, faint — "hidden" is the model's estimate). A placement is dashed until
Accepted, and drawn whatever the layers say, as Fix Tracker shows hidden points.

**Where it is edited and kept.** The dialog is the first answer; afterwards the **sidebar's Wheels
section is the only editor** (rule 15) — the 3D view shows a wheel and never edits one. Review is
non-modal there (Accept / Flip / Undo Click / Go to Frame / Cancel). Accept, a re-fit, a check and a
removal are each one `SetWheelCommand` carrying whole wheels. Each wheel is `pose-3d/<name>.wheel.toml`
(D-099's rule: beside the data, written from the mutation funnel): the clicks are the authority; the
geometry, fit report, binding and checks are stored so reading it back needs no calibration. A
removed wheel keeps its file, marked `removed = true`. Generated bars are never written into
`_eks.custom_markers.csv`.

**The rig's semantics come from its plugin.** `SessionLayout.rotary` (`RotaryHint`) names the
channel and, when `trial_config.yml` has `hardware: wheel_bar_count / wheel_radius /
wheel_radius_units`, the wheel's numbers. It only pre-fills the dialog. The 3D units are declared
per wheel rather than written into `calibration_ref.txt`, which labs edit by hand and which this
feature should not rewrite.

**Cost.** Fit with six bars and a typed radius: 9 ms; one frame's bars for three cameras: 0.26 ms;
settling three checks: 10 ms (`tests/benchmarks/test_bench_wheel.py`). The fit runs on a click and
stays on the UI thread, under the 30 ms ceiling. Bars are generated once per frame shown and cached
by frame index; panes only project them; no file is read on the paint path.

**Not done, deliberately.** A placed wheel's clicked ends are not draggable — Re-place clicks them
again with the same settings and swaps the wheel in as one step. The ratio is not fitted: the
modulo-one-gap aliasing makes a fitted ratio untrustworthy from a few checks.

---

## 2026-09 · D-114 · D-112 brought into line: no modal from a switch, nothing overwritten, the encoder's unit measured

A review of the D-112 branch against AGENTS.md found these; each is now fixed and pinned by a test.

**Reprojection never opens a dialog from a switch (rule 11).** Switching `tracking.reprojection`
on without a calibration used to open the Import/Compute modal -- from the View-menu checkbox, from
a pane's context menu, and from **Show All**, none of which asks for a dialog. Declining it then
switched the overlay off from inside the toggle, recording an "off" before the outer "on" and
leaving the undo history out of step with the state (rule 14). Now the switch is recorded once,
the overlay stays on (it draws nothing without a calibration), and a notification offers "Choose
Calibration…". The question itself is asked only for a gesture that needs a calibration: Add 3D
Marker, Add Wheel, or that action.

**Calibration failures go through the presenter (rule 12).** `CalibrationError` has its own
presentation, and the controllers call `report_failure` with it; no exception text is shown as the
message. `WheelFitError` (D-113) likewise.

**Nothing in a data folder is overwritten.** Importing or fitting a calibration used to replace an
existing `calibration_ref.txt` -- which labs edit by hand -- and a second fit replaced the first
`calibration_fitted.toml`. Now an existing reference is renamed to `calibration_ref.<date>.txt`
before the new one is written, and a fitted file takes the first unused name
(`calibration_fitted.toml`, `-2`, `-3` …). A reference naming a Windows path (`C:/…`,
`\\server\…`) is kept as written instead of being joined onto the local folder, so the broken
link is reported by the name the lab wrote.

**Markers never beside a raw video.** A camera without a 2D pose file had its markers written as
`<video>.custom_markers.csv` in the recording folder. They now go to `pose-3d/<Camera>.custom_markers.csv`;
a file the first build left beside a video is still read until the new one exists.

**The encoder's velocity is rpm, measured.** D-112 relabelled `encoder_velocity` from `deg/s` to
`rpm` with no record. Checked on the lab's 09-35-24 session (read only): over 60.9 s the unwrapped
position changes 1157.6° while the velocity column integrates to 192.45, a ratio of 6.015; six
10-second windows give 5.98–6.04. 1 rpm is 6 °/s, so the column is rpm and the old label was
wrong by that factor. `encoder_angle` (the position unwrapped into cumulative degrees) is the
channel a wheel is turned by (D-113).

**Module size.** `custom_marker_controller.py` (783 lines) is split into
`rig_paths.py` (the one frame-on-screen authority and the recording's paths),
`calibration_controller.py` (resolve / import / fit / reproject) and the marker flow;
`video_overlay.py` and `video_grid.py`, which D-112 pushed past 500, hand their marker,
reprojection and wheel code to `marker_overlay.py` and `video_grid_overlays.py`. The encoder's
`read_chunks` is split into line parsing and chunking, with the turn unwrap its own class.

**The 3D pane stays one video column wide.** The reprojection button sat alone in the header's
last column, whose width then set the pane's minimum; `test_tracking_pane_appears_once_a_source_has_triplets`
had failed since D-112. It now spans the two columns the Bones and Fit View controls hold.

**Tests the D-112 code shipped without**: `test_calibration.py`, `test_calibration_ref.py`,
`test_custom_markers.py`, `test_calibration_worker.py` (synthetic rig; the fit reprojects within
3 px of the cameras that made the tracking), `test_custom_marker_controller.py` (place, drag,
delete, undo, files, adoption, and the no-modal guarantees), and the encoder's unit and unwrap in
`test_aol_loaders.py`.

---

## 2026-09 · D-115 · Wheel placement collects complete bars across the calibrated views

The Data Streams header exposes Add Wheel beside Add 3D Marker, through the same QAction as the
Edit menu. It uses the existing calibration and camera-click workflow, then the D-113 wheel fit;
clicked ends remain wheel evidence in the wheel file rather than separate custom-marker records.

The guided input is both ends of two or three neighbouring bars. Each end advances only after a
click in every calibrated camera, and Accept is available only after all chosen bars are complete.
On a three-camera rig this means all three views for every end. The older Next End shortcut that
allowed a partial set of views is removed from the review panel. Clicks are labelled rings painted
above tracking so the user can check where each camera's evidence landed before accepting the fit.
The fit, generated geometry, encoder binding, undo command, and wheel file remain D-113's.

Availability refreshes when a video pane is actually created. Video probes finish out of order,
and a later pane can be built from the queue after its probe callback has already run; refreshing
only at probe completion left both marker and wheel buttons greyed out with three cameras visible.

---

## 2026-09 · D-116 · Wheel clicks are selectable evidence; missing views are projected, not filled

D-115's requirement for every calibrated camera at every bar end made a missing or occluded view
block the whole wheel, and the automatic sequence gave too little feedback about what the next
click meant. The user may now select any of the six named endpoints in the Wheels panel, or use
Next Point to work through one camera before the next. The selected point, its click count and the
camera's state are visible while placing. A real click is a labelled ring.

Two real camera clicks locate one endpoint in 3D. That point is projected into unclicked calibrated
views as a dashed diamond labelled “projected”; clicking it makes a real observation. Projections
are display estimates only: they do not enter `EndClick.views`, the fit, or the wheel file. One
camera click cannot fix depth and produces no projected point. Accept needs both ends of at least
two bars to have two real views each; a started third bar must meet the same rule. This replaces
D-115's all-views gate while retaining its one-command Accept and D-113's fit.

---

## 2026-09 · D-117 · Wheel evidence travels with recordings; reusable setup lives in preferences

A placed wheel, including its real camera clicks, fit, geometry and encoder binding, stays in
`pose-3d/<name>.wheel.toml` (D-113). Clearing application preferences cannot erase that evidence.
The reusable bar count, calibration units and optional measured radius live in the declared
`wheel/*` QSettings preferences. Add Wheel offers one inline choice to remember a first setup or
update an existing one; the dialog also offers Forget saved setup. A recording's `RotaryHint`
takes precedence, and a wheel name and encoder source are chosen for each recording. Saved setup
is labelled as reusable preferences rather than cache, because users may clear a cache at will.

The wheel editor and review move from Sources into a scrollable Wheels inspector tab. Starting or
re-placing a wheel selects that tab, so its point sequence and fit stay in view. Done Labelling
saves the fitted wheel and exits click mode through the existing one-command Accept path;
Discard Clicks exits without saving. The original Sources, Values, Messages and Changes tab
indices are preserved so saved inspector positions remain meaningful.

---

## 2026-09 · D-118 · Dismissing recovery silences that work across launches

D-105 kept a dismissed recovery snapshot as the only copy of unsaved work, but offered that same
snapshot again at every launch. Dismiss now stores a fingerprint of its session path and state in
the application data directory. `pending_recovery()` suppresses a snapshot with that fingerprint,
even when another autosave writes the same state with a fresh timestamp. A different state is a new
offer. The snapshot remains intact after Dismiss; Restore and Reset Session clear it. The generic
notification strip accepts an optional dismissal callback and does not call it for the offered
action, so Restore cannot accidentally mark its own snapshot as declined. This changes D-105's
repeat-offer behavior while keeping its data-preservation rule.

---

## 2026-09 · D-119 · Two complete bars are enough to finish wheel labelling

Done Labelling becomes available once both ends of bars 1 and 2 have real clicks in two calibrated
cameras each and the fit succeeds. The third bar improves a fit when complete; starting it no
longer blocks finishing. Its partial real clicks remain in the wheel file as observations, while
`fit_wheel` uses only bars with both triangulated endpoints. Projected points stay display-only.
This supersedes D-116's requirement to finish or undo a started third bar. The review explicitly
states when an incomplete third bar is excluded from the fit.

---

## 2026-09 · D-120 · Wheel placement targets use displayed pixels

Wheel click coordinates remain in source-video pixels for fitting and file evidence. The target
for confirming a projected endpoint is eight displayed pixels across zoom levels: the controller
uses the pane's current frame transform to convert that radius back to source pixels. A fixed
source-pixel tolerance made the visible diamond hard to hit when several cameras were squeezed
into narrow panes. The placement cue is elided to the pane width so it does not disappear past
the edge; the full instruction remains in the Wheels tab.

---

## 2026-09 · D-121 · An inconsistent fit never becomes visible wheel geometry

A numerically solved fit is not necessarily a credible wheel. A reported placement had a width
many times its radius, large reprojection errors, and nonadjacent fitted slots; the UI saved and
drew its dense generated bars as a long barrel. `core/wheel.py::fit_issue` now
checks the fit against its own clicked evidence: bars declared adjacent must map to adjacent slots,
and median reprojection error must stay within the larger of 8 source pixels or 5% of the clicked
bar's median image length. The ratio adapts to video resolution; the floor allows ordinary click
noise on a short distant bar. The same check governs review, Done Labelling, video and 3D drawing,
and encoder verification. Existing wheel files and their clicks remain intact, but unreliable
geometry is hidden and the Wheels tab explains how to Re-place it. This prevents a misleading
model from being presented as accepted evidence while preserving the observations for correction.

---

## 2026-09 · D-122 · Done Labelling is live from bar 2's last point; bad fits are saved hidden

Done Labelling becomes available as soon as both ends of bars 1 and 2 have real clicks in two
calibrated cameras each and any fit exists. It stays available through an optional third bar.
D-121's quality check no longer gates it. When `fit_issue` rejects the fit, Done Labelling still
saves the wheel: its clicks go to the wheel file and its geometry stays hidden in video and 3D.
Verify stays disabled, and a notification offers Re-place. The alternative was a greyed-out
button whose only escape was Discard Clicks, which destroys the user's labelling. That is the
refusal rule 10 forbids, and it loses evidence D-113 treats as the authority. D-121 still decides
what is drawn and verified; it no longer decides what may be kept.

A third bar can only help. `wheel_placement.fit_labelled` fits every bar whose ends are located.
If that fit fails, for example because bar 3's ends were clicked in the opposite order, it
fits bars 1 and 2 alone. It does the same when the fit fails `fit_issue` while bars 1 and 2 alone
pass, for example because bar 3 was stepped over. The review says bar 3 was left out and why.
Bar 3's clicks stay in the wheel file as observations, and re-fitting a placed wheel uses the
same rule. The placement state and review text moved to `ui/controllers/wheel_placement.py`, and
placed-wheel edits to `ui/controllers/wheel_edits.py`. That keeps each module under the
AGENTS.md size limits.

Generating the wheel is announced, not a separate step. The fit already runs after every click,
in 10 to 20 ms, and draws the dashed preview. A Generate button would add a step without adding
information, and a progress dialog for 20 ms of work is the modal rule 11 bans. The notification
strip instead says when the first wheel is generated and when the preview becomes hidden. It
says each change once, not on every click.

---

## 2026-09 · D-123 · The clicks decide the wheel, and it is always drawn

A reported wheel was saved and then drawn nowhere. The Wheels tab said "Geometry hidden: the
clicked bars do not form neighbouring slots", with a 12.5 cm radius, a 111.1 cm width and a
139 px worst click. Three choices combined to cause this, and each is reversed here.

**Clicked bars are neighbours in click order.** `_slots` rounded each bar's own angle to a slot.
A typed radius in the wrong units, here cm against a calibration in mm, shrank the slot pitch
tenfold and put bars clicked side by side about ten slots apart. The user was asked to click
neighbours, so that is now taken as given; only the direction round the wheel comes from the
geometry. A skipped bar shows as a large worst-click error instead of an invisible wheel.
`WheelFit.skipped` and `fit_issue`'s `bars_not_neighbours` remain for wheel files written before.

**A typed radius that contradicts the clicks gives way to them.** `fit_labelled` tries the clicks'
own radius when the typed one yields no plausible fit. The review names both radii, and says so
when they are about 10×, 100× or 1000× apart, the signature of wrong 3D units. D-113's typed
radius still wins whenever it fits.

**The wheel is always drawn, however poor.** D-121 hid geometry `fit_issue` doubted, in the video,
in 3D and in Verify. The user could not see what their clicks had produced, so could not judge
or correct it. `fit_issue` now only words the warning ("Poor fit. …") and the Re-place offer.

The extra attempts took a fit to 55 ms, past rule 3's 30 ms. Fitting therefore moved to
`engine/wheel_fit_worker.py`, started through `MainWindow._run_job` like any job. That registers
it in the status bar and Tasks panel. One fit runs at a time, and a click during it is fitted
when it returns. The Wheels tab shows "Generating wheel…", and Done Labelling waits for the fit
of the latest clicks. There is no Generate button, and no progress popup: rule 11 bans the
popup, and 50 ms of work needs no bar. A mirrored candidate that starts at least 50× worse than
the best is refined only for Flip. Measured, genuine mirrors start within 2× of each other and
hopeless ones 200× to 13000× apart. That keeps the six-bar fit at its old 9.5 ms.

---

## 2026-09 · D-124 · A wheel's encoder latency is the encoder's own offset

Users see a constant delay of about 0.12 s between the encoder and the cameras. The wheel's row
in the Wheels tab now has an **Encoder offset** field. It is not a wheel-only latency: it edits
the encoder source's own offset, the one its Sources row shows, through the same
`set_sensor_mapping` and `_on_sensor_mapping_changed` path, so it is undoable. A delay kept on
the wheel would give one source two timings (rule 1): the wheel would turn at one time while the
encoder's plots showed another. With the shared offset they cannot disagree, and the wheel
already reads the encoder through its live `TimeMap` (D-113). A change made in either place
shows in both.

The Wheels tab also carries **Wheel model** and **Wheel bars out of sight** check boxes. They
are `ActionCheckBox`es on View → Overlays' own actions, a second way to reach one switch, not a
second switch (rules 13 and 15). For followers to hear an undo, `_apply_overlay_state` no longer
blocks those actions' signals. The resulting echo reaches `_on_overlay_toggled`, which ignores a
state already held, so nothing is recorded twice. The same change fixes the 3D pane's
reprojection button, which used to keep its old state after an undo.

View → **Fit All Videos** (`Ctrl+Shift+0`, plus a Data Streams header button) sets every camera
back to 1.00× with no pan, as each pane's own reset does. The plots' **Fit all** is unchanged:
it fits their Y range, and the two are named differently so they cannot be mistaken.

---

## 2026-09 · D-125 · A reopened session's wheel draws on every camera

Wheels and markers read back from disk are drawn through the calibration, and
`calibration_quietly` loaded it only when a wheel or marker file was read. On reopening, the
camera panes arrive one at a time. If fewer than two were open at that moment, no calibration
loaded. If two were, it covered only those two and then returned early for good, so the third
camera never drew the wheel, even with View → Overlays → Wheel model checked. Two changes fix
it. Each time a camera pane is added while wheels or markers exist, the quiet load is retried
and both are redrawn. A calibration that covers fewer cameras than are now open is re-read
for them, keeping the same calibration file.

---

## 2026-09 · D-126 · Controls sit under what they act on

The Data Streams header had become the place every button went. It held Flag Frame, Fix
Tracker, Add 3D Marker, Add Wheel, Snapshot, Fit All Videos, Fullscreen Toggle and Reset Zoom,
beside the lanes' own Hide, far from the videos and plots those buttons act on. Controls are now
grouped under their subject, top to bottom:

* **Videos**, then `ui/view_toolbar.py`: Flag Frame (it marks the frame on screen), Fix Tracker,
  Add 3D Marker, Add Wheel…, Snapshot, Fit All Videos and Fullscreen Toggle. The toolbar spans the
  video column only, beside the 3D view, whose header is taller. The row therefore costs no
  height, keeping the 640×480 guarantee (`test_ui_layout_resize.py`).
* **Plots**, then their controls row (Live, Fit all, Rows, Reset) and the time span. The plots'
  controls moved from above the rows to below them.
* **Data Streams lanes**, then Hide and the status line.
* **Play controls.**

The Data Streams "Reset Zoom" was a twin of the plots' own Reset: the same command under a second
label (rule 15). It is removed rather than moved. Snapshot and Fullscreen keep their plain
buttons; making them `ActionButton`s would rename them to their menu entries' longer labels.
This supersedes where D-027, D-112 and D-113 put the placement buttons, not what they do.

---

## 2026-09 · D-127 · An empty window belongs to the drop target

At first launch, a restored layout could give most of the height to an empty plot area and
empty Data Streams lanes, squeezing "Drop recordings here" into a scrolling band above them. While
nothing is loaded, `_apply_empty_layout` pins both placeholders to their minimum through the
proportion store, which enforces each pane's minimum on any platform's fonts. The ratios held
before, restored from settings, come back with the first recording. `save_geometry` does not
save the vertical and content splitters in this state, so the empty arrangement never replaces
the user's own.

---

## 2026-09 · D-128 · A wheel's bar diameter is set by eye and drawn at its projected width

The clicks are on bar centre lines, so they cannot measure how thick a bar is. The user sets it
instead: each placed wheel's row has a **Bar diameter** slider, from 0 to the gap between bar
centres, beyond which bars would overlap. The slider sits beside a number in the 3D units. Every
camera draws each bar as a translucent band as wide as its diameter projects there. That width
is `core/wheel.py::bar_widths`, the offset perpendicular to both the bar and the ray to it, which
the tests check against the projected cylinder's silhouette. The 3D view draws the same band at
its own scale. Sliding until the band matches the real bars reads off their diameter.

`Wheel.bar_diameter` is display-only: fitting ignores it, it is kept across Re-place, and it is
saved in the wheel file, where a missing value reads as not set. Dragging follows Fix Tracker's
pattern. The window draws a preview (`_wheel_diameter_preview`) without recording anything, so
a drag is neither dozens of undo steps nor a file write per pixel. Releasing or typing commits
one `SetWheelCommand`, and `merge_with` joins a run of diameter-only steps (held arrow keys)
into one undo step.

---

## 2026-09 · D-129 · Bar cylinders in 3D only; the camera views keep plain lines

D-128 drew a translucent band of the projected diameter over every camera, and a flat thick
stroke in the 3D view. The user asked for plain bar lines on the videos, where the footage itself
shows the bars, and the flat stroke read as a strip, not a bar. The camera views are back to
D-113's thin lines, and `bar_widths` went with the band, since nothing else used it. In the 3D
view, `ui/cylinder_paint.py` draws each bar as a cylinder. In the orthographic view its outline
is a band exactly one diameter wide, shaded dark at the edges and light down the middle, and
closed by end faces drawn as ellipses whose short axis is the diameter times how far the bar
points toward the viewer. Bars are painted back to front, so a nearer bar covers a farther one.
The bar diameter, its slider and its storage are unchanged from D-128.

---

## 2026-09 · D-130 · A typed bar diameter is a real length, scaled by the wheel itself

With a measured radius of 12.5 cm and a fitted radius of 172.9 calibration units, a 3 mm bar typed
as 0.3 drew 14 times too thin. D-128 took the diameter in calibration units, and D-123 builds the
wheel from the radius the clicks imply whenever a typed one contradicts them. The user had to
type calibration-space numbers, which looked "much too high" against a ruler.

The two radii are the same length in two unit systems, so their ratio converts any length the
user types. `Wheel.world_per_unit` (fitted ÷ measured radius; 1 with no measured radius) scales
the stored `bar_diameter`, which is now in the measured radius's units, into the space the wheel
is drawn in. The slider's range is the bar spacing in those units, the box shows four
significant figures, and the fit report names the ratio ("1 cm = 13.8 calibration units"). A
diameter saved under D-128 was in calibration units and must be set again. When the measured
radius was used in the fit, the ratio is 1 and nothing changes.

---

## 2026-09 · D-131 · The wheel reads the encoder through the plot's own reader

The wheel took the encoder source's live `TimeMap` from its plot rows but opened a second
`PyramidReader` on the same cache and took the *nearest* sample. The Values tab takes the last
sample at or before the time. The two paths agreed to within one sample, but they were two
authorities for one number (rule 15). When a user asked whether the wheel used the values the
plots show, the answer was "almost". `wheel_display.sample` now finds the plot row for the bound
channel and calls its `MappedChannelReader.sample_at`, exactly as the Values tab does. A test
checks it against ground truth: an encoder at 36°/s, offset 0.12 s through the Sources path,
reads 36 × (t + 0.12) and equals the plotted value.

The rest of the chain was audited at the same time and holds. A frame number becomes a time
through one reference camera for placing, drawing and the zero reference. `bar_ends` turns by
the angle in degrees. The turn is sign × ratio × (reading now − reading on the labelled frame).
Its one unstated assumption, that the encoder channel is an angle in degrees, is what Ratio
exists to correct.

---

## 2026-09 · D-132 · Pose roles are generic; recording plugins supply their own assignments

A tracking file's coordinate columns say what it can carry, but not whether it is the 3D pose,
a camera's 2D overlay, or data to plot. `TimeSeriesSource.pose_roles()` declares which pose
uses a loader supports. Direct imports offer those uses in the import review; 2D requires a
named video. The selected `role` and `overlay_video` travel in import config and are replayed
on session restore. A recording plugin may declare them in its `SessionItem.config`, as AOL
already does. AOL retains its own file detection, camera pairing and wheel hints. A declared
pose without complete coordinate groups falls back to plotted channels with a warning.

Wheel files belong to the recording, not to the presence of a tracking source. Opening a video
also discovers saved wheels in the recording's `pose-3d/` directory through a registered worker;
the nearest shared parent of open cameras names that folder for generic recordings. Existing
in-memory wheels take precedence over a read that finishes later. Placing a new wheel still
requires calibrated camera views and the user's clicks; tracking is optional.

---

## 2026-09 · D-133 · The recovery snapshot is unconditional; the launch-time offer is a preference

**Context:** D-105 completed the launch bar D-089 specified, and the bar then appeared at nearly
every launch. That is not a bug in the rule: `write_recovery` runs on every quit, and a dismissal is
remembered per snapshot *content* (D-118), so work that changed since the last dismissal is
correctly new work and correctly a new offer. For anyone who habitually works without saving —
which is the user this whole feature exists for — the result is a sticky notification to clear by
hand at the start of every session, in the one strip that also carries failures. A strip that has to
be cleared before it can be read is the surface D-107 built, worn down.

**Decision:** the snapshot stays unconditional. The *bar* is a declared preference,
`storage/offer_recovery_at_launch`, **default off**, and the snapshot is reachable at any time from
**File → Recover Unsaved Work…**, which greys out with its reason when there is nothing to recover.
`MainWindow.__init__` still reads the snapshot on every launch and holds it in `_pending_recovery`;
what the preference gates is only whether a message is posted. So the preference trades
discoverability, not protection, and its help text says exactly that — the dialog renders help text
as both the tooltip and an inline note, so there is nowhere for the distinction to hide.

The dead switch it replaces is the other half of the decision. `storage/keep_recovery` shipped with
WP-7 and no reader in `src/`, so a user could turn off the safety net and lose nothing but their
confidence in the dialog; worse, honouring it as labelled would have contradicted D-089's
"written unconditionally". A preference that cannot be honoured is removed, not implemented.

**Alternatives rejected:** remembering the dismissal per *session* rather than per snapshot content
(it silences genuinely new unsaved work, which is the one thing the fingerprint exists to avoid);
making the bar transient so it self-clears (it is the only in-session route back to the work, and
D-107 made sticky-vs-transient a statement about whether a message can be missed); gating the
snapshot write instead of the message (the user asked to be un-notified, not unprotected, and
D-089 forbids it); leaving the bar mandatory and the snapshot unreachable from a menu (that is the
status quo, and it is why the preference was wanted).

**Consequences:** `MainWindow` holds `_pending_recovery`, read once at launch rather than re-read
by the File command's precondition — preconditions are re-answered on every source change and every
menu that opens, and file IO does not belong on those events (rule 3). Every
`recovery.clear_recovery()` in `session_controller` is now followed by `forget_pending_recovery`, or
the held offer would outlive its file and put pre-reset work back over a workspace the user emptied
on purpose. `tests/test_hot_exit.py` turns the preference on for every assertion about the strip and
covers the quiet launch, the File command, and that a reset stops it offering.

---

## 2026-09 · D-134 · A success never queues behind another success

**Context:** dropping three tracking files posted three "Imported <name>" lines. The strip shows one
message and queues the rest (D-107), and each success waits out the six-second timer of the one
before it, so a routine three-file import held the notification strip for eighteen seconds, showed
"+2 more", and offered a Dismiss button for work that had already finished and was already listed
in the sidebar. The queue exists so an unread *failure* cannot be evicted. Applying it to successes
turned the one surface that must be worth reading into a surface that has to be cleared.

**Decision:** only the newest success is kept. A success posted while another success is showing
replaces it; a success posted while a failure holds the strip waits, but it replaces any success
already waiting. Failures and offers are untouched — rule 1 still forbids displacing them, and no
sticky message is ever dropped for another.

**Alternatives rejected:** coalescing into "Imported 3 files" (it needs the strip to know which
messages are the same *kind*, which is a second authority on message identity beside `same_as`);
shortening the timer (it makes every success harder to read to fix a problem only bursts have);
dropping import successes entirely (the feedback surface is the contract that long work reports
somewhere, and the Tasks panel is not where a user looks for a result).

**Consequences:** `NotificationStrip._forget_queued_successes` runs when a transient message is
queued behind a sticky one. `tests/test_feedback_surface.py` covers the burst, the burst behind a
failure, and that two failures with a success between them still both arrive.

---

## 2026-09 · D-135 · Preferences stays in the File menu on every platform

**Context:** D-022.3 required a Preferences action to carry `PreferencesRole`, and it did. On macOS
that role moves the item out of the File menu and into the *application* menu — which is named
after the running process. AvialSync is a Python application people start from a conda env or a
terminal, so the application menu reads "python", while the File menu, the command palette, the
user guide and this repository's own documentation all say File → Preferences…. The result is a
settings dialog the user cannot find in the menu it is documented to be in.

**Decision:** the Preferences action carries `MenuRole.NoRole` and lives in the File menu on all
three platforms, keeping `StandardKey.Preferences` (Cmd+, / Ctrl+,). Quit and About keep `QuitRole`
and `AboutRole`: those two are in the application menu on macOS whatever it is called, they are
where a Mac user's hand goes, and `QuitRole` is a notarization requirement (D-022.3).

**Alternatives rejected:** renaming the application menu (on macOS it comes from the bundle, so it
is right in a packaged `.app` and unreachable from a `pip install`, which is the case that fails);
duplicating the item in both menus (two actions for one command, which rule 15 forbids); branching
on whether the process is bundled (a platform branch whose behaviour the documentation then cannot
state in one sentence).

**Consequences:** `tests/test_interaction_standard.py` asserts the item is in the File menu, that
its role is `NoRole`, and that Quit and About keep theirs. This supersedes the Preferences half of
D-022.3, whose original line deferred the question because no settings dialog existed yet.

---

## 2026-09 · D-136 · A pose point is named for its individual as well as its body part

**Context:** the tracking loader recognised only the three-row DeepLabCut header
(`scorer` / `bodyparts` / `coords`). A multi-animal export inserts `individuals` as row two, so
`can_open` scored it 0.0 and a maDLC CSV dropped onto AvialSync fell through to the generic CSV
loader as anonymous columns — no overlay, no pose role. The header shape was also assumed in two
further places that read the same file: `core/pose_export.py` skipped exactly three rows and
indexed columns by body part, and `engine/calibration_worker.py` did the same.

Indexing by body part is the part that silently corrupts. A maDLC file repeats `snout` once per
animal, so a `(part, coord) -> column` map keeps whichever animal came last. A correction made on
`conSpecific` would have been written into `testMouse`'s columns, in a file that reads as valid
DLC output and says nothing about what happened.

**Decision:** `core/pose_header.py` is the one place that parses a pose CSV's header block. It
reports how many rows the header occupies and, per column, `(point, coord)` — where *point* is
`individual_bodypart` for a multi-animal file and the bare body part for a single-animal one. The
loader names its channels from it, the corrected-copy exporter indexes its columns from it, and the
calibration reader names its 2D points from it, so a correction keyed by point name lands in the
columns that point was read from. DLC's reserved `single` individual (arena corners and other
unique parts) is prefixed like any other: one rule that always holds beats a shorter name in one
case.

**Alternatives rejected:** keeping the bare body-part name and carrying the individual beside it
(two identities for one point, and every consumer has to thread the second one through —
`OverlayTrack.points`, `PointKey.point`, the corrected-copy index); flattening only when a name
collides (the naming then depends on which animals a session happens to contain, so a saved
correction stops matching when a file gains an individual); a separate multi-animal loader
(`can_open` would have to arbitrate between two loaders for one format, and the export and
calibration readers would still have been wrong).

**Consequences:** channel and overlay point names for multi-animal files are
`testMouse_snout_x`, not `snout_x`. `tests/test_pose_header.py` covers both header shapes, the
repeated-body-part case and the non-pose file; `tests/test_loaders_tracking.py` and
`tests/test_pose_export.py` cover the loader and the corrected copy end of it. A pose CSV that is
not one of the two shapes is now refused by `TrackingLoader.open` with a `SourceOpenError` naming
what it found, rather than mis-parsed.

---

## 2026-09 · D-137 · A tracking file's frame rate comes from its camera, never from a dialog

**Context:** D-019 resolved the frame rate of a frame-indexed source by asking. One video loaded →
a "Confirm Frame Rate" box pre-filled from it; several → a dropdown of filenames; none → type a
nominal rate. Three modal prompts in front of a drag-and-drop, for a number the application
already holds — and the one-video box *discarded what the user typed*: it read
`_, ok = QInputDialog.getDouble(...)` and returned the pre-filled rate whatever the field said.

The rate was also the container's claim, `stream.base_rate`. D-072 already records that this is a
claim VFR media contradicts. Measured on a real 10-minute maDLC recording (18037 frames, VFR
19.2–32.3 fps): placing the tracking at the assumed 30.0 puts its last row 0.762 s before the
frame it belongs to, and at the container's nominal 29.970 still 0.161 s before it. At the
measured 29.962 the error is zero.

**Decision:** nothing asks. `import_controller.frame_rate_for_tracking` derives `(fps,
provisional)` from the loaded cameras: the camera the import review already declared this pose
file overlays, else the single loaded camera, else several that agree. Cameras that disagree with
nothing naming one, or no camera at all, place the source at an assumed 30 fps and return
`provisional=True` — which sets `fps_provisional` on the import and raises the existing "Frame
rate assumed, not read" badge. Each pending source resolves its own rate when a camera loads, so
one waiting on a camera that has not arrived keeps waiting instead of being dated by somebody
else's video. `window._video_fps` now holds the **measured** rate; `VideoMetadata.nominal_fps`
remains the container's claim for readouts that mean the claim.

Exactness beyond a rate is unchanged and is what `calibrate_overlay_timing` is for: it recovers
each row's frame index and pins it to that frame's measured presentation time, which is the only
thing that is correct for VFR. The rate's job is to make that index recoverable and to place the
source before a camera is known.

**Alternatives rejected:** keeping a pre-filled confirmation (it asks the user to read a number
off the video and type it back, and D-107 already rejects a modal that reports what the
application knows); refusing the import until a video is loaded (rule 10 — never block, always
inform; the provisional path and its badge exist precisely for this); guessing the first camera
silently when several disagree (a wrong camera's rate is indistinguishable from a right one once
the dialog is gone, so the guess has to be flagged); feeding the video's frame times to the loader
instead of a rate (it would make `calibrate_overlay_timing`'s index recovery fail, replacing one
authority over overlay timing with two).

**Consequences:** supersedes D-019's resolution order; `MainWindow._resolve_tracking_fps` is gone
and `_rebind_frame_indexed_sources` takes no rate. `tests/test_frame_indexed.py` covers each
branch, including that a declared camera outranks every other and that the wrong camera never
rebinds a source waiting for its own.

---

## 2026-09 · D-138 · An overlay layer's default is the registry's, and nobody else's

**Context:** `PaintCanvas.__init__` set `_points_visible`, `_point_labels_visible`,
`_corrections_visible` and `_show_legend` to literal `True`. The registry declares
`tracking.point_labels` as `default_visible=False` (D-090). Two authorities for one default, and
they disagreed on exactly that layer.

The disagreement was reachable because `VideoGrid.apply_overlays_to` — the call a newly built pane
goes through — returns early while `_overlay_resolver` is unset, and the resolver was only
installed by `_apply_overlay_state`, which ran on a toggle, on clearing a per-camera override, or
on a session restore. A fresh session that did none of those built its first camera with the
canvas's own literals. The menu showed "Body-part names" unchecked while the pane drew them, and
the first click on that checkbox then set the state to the value already on screen — a toggle that
visibly did nothing.

**Decision:** `overlay_registry.default_visible_for(overlay_id)` is the one answer, and
`PaintCanvas` seeds every layer flag from it rather than from literals. `MainWindow` installs the
resolver at the end of `_build_overlays_menu`, so `apply_overlays_to` works for the first pane of
a session that has toggled nothing.

**Alternatives rejected:** correcting the canvas literals to match the registry (it leaves two
places to change and the next layer drifts the same way — rule 15 is about the second authority,
not about its current value); having the pane read the registry itself (a pane must not resolve
per-camera overrides; that is the window's job, which is why `apply_overlay_visibility` takes a
resolved map); calling `_apply_overlay_state` from pane construction instead (it would push every
pane's state on every pane build, for a problem that is about the resolver being absent once).

**Consequences:** body-part names are off until asked for, on a fresh session as well as a
restored one, and the checkbox now agrees with the pixels on the first click.
`tests/test_overlay_registry.py` covers the canvas seeding, `default_visible_for` over every
registered layer, and that a pane built before any toggle still receives the resolved state.

---

## 2026-09 · D-139 · A DeepLabCut sidecar is not a camera, and a loose point still has a name

**Context:** dropping a DeepLabCut output folder opened a third video pane for
`..._full.pickle`. `_NOT_VIDEO_SUFFIXES` listed `.pkl` and not `.pickle`, which is the spelling
DLC actually writes, so the file fell through to the probe; FFmpeg's deliberately permissive
detection reported a four-frame 25 fps stream, the pane opened, and every decode raised
`InvalidDataError` after the probe had blocked the UI thread for 2.8 s. The same folder also holds
`_meta.pickle`, `_assemblies.pickle` and `_el.pickle`.

Separately: a pose file imported as plain data channels reaches the overlay through
`PaintCanvas.set_readers`, not as a named track. `_draw_loose_readers` drew a coloured dot and no
text at all, and consulted no layer, so "Body-part names" did nothing for it. That is the case
where the names matter most — nothing else on screen says what the dots are — and it reads as the
switch being broken rather than as the file having come in the wrong way.

**Decision:** `.pickle` joins `.pkl` in `_NOT_VIDEO_SUFFIXES`. `_draw_loose_readers` names each
point through `_draw_point_label`, gated on the same `tracking.point_labels` flag as
`_draw_track`, so one switch governs every named point the overlay draws.

**Alternatives rejected:** dropping the probe fallback (it is what lets an unlisted container
still open, which D-075 wanted); having the probe reject short streams by frame count (a genuine
four-frame clip exists, and the rule would be about length rather than about the file being a
pickle); leaving the loose path unnamed and relying on the user importing as a pose instead (the
overlay would keep drawing points that no registered layer can name, which rule 13 forbids).

**Consequences:** a DLC folder drop no longer offers its pickles as cameras.
`tests/test_loaders_video.py` covers the exclusion and the DLC sidecar set;
`tests/test_video_pane_timing.py` covers loose-reader naming in both switch positions. Still open
and deliberately not changed here: `VideoGrid.set_tracking_readers` broadcasts loose readers to
**every** camera, so a pose file imported as channels draws its dots over all of them — correct
routing needs the pose role, which is the import-review choice this does not replace.

---

## 2026-09 · D-140 · One pose schema, declared by the loader

**Context:** a pose source's structure is destroyed at the loader boundary and guessed back
downstream. `TimeSeriesSource` speaks flat channels — `ChannelInfo(name, unit, dtype, rate_hz)` —
which is the right contract for a voltage trace and the wrong one for a tracked point. It carries
no individual, no body part, no axis, no likelihood, no distinction between a coordinate and a
derived column, and no statement of whether the file is 2D or 3D. Each consumer recovers what it
needs by splitting `_x` off a channel name.

Nine call sites across seven files do that today: `ui/video_overlay.py` (loose readers),
`ui/tracking_3d_pane.py`, `ui/controllers/import_controller.py` (twice — `_has_pose_coordinates`
and `register_tracking_source`), `core/custom_markers.py`, `engine/calibration_worker.py`,
`loaders/aol_eks_loader.py` (twice) and `loaders/aol_session_loader.py`. Four files additionally
re-open a pose file to re-read its header: the tracking loader, the calibration worker, the
corrected-copy exporter and the EKS loader.

Three shipped defects came from exactly that duplication, which is the argument for fixing the
cause rather than each instance:

- D-136: multi-animal support had to change three files, because the loader, the corrected-copy
  exporter and the calibration reader each independently keyed a point by body part, and each
  independently collapsed two animals that share `snout` into one.
- `AOLEksLoader.can_open` decides whether a file is 3D by counting columns ending `_x`/`_y`/`_z`
  and testing the count against `% 3 == 0`, without checking that any body part holds all three.
  A flat 2D file with three body parts is therefore claimed as 3D tracking and one with two is
  not — a classification that depends on how many points the user happened to track.
- `ui/tracking_skeleton.py` exists solely to "map declared body-part names onto the point names the
  cache holds". It is a whole module standing in for the identity the loader could have stated.

**Decision (proposed):** a headless `core/pose.py` holds the shape, and the loader declares it.

```python
@dataclass(frozen=True)
class PosePoint:
    individual: str  # "" for a format with no individuals
    bodypart: str
    axes: tuple[str, ...]  # ("x", "y") or ("x", "y", "z")
    has_likelihood: bool

    @property
    def name(self) -> str: ...  # the one place a canonical name is decided


@dataclass(frozen=True)
class PoseSchema:
    points: tuple[PosePoint, ...]
    frame_indexed: bool
    derived: tuple[str, ...]  # x_ens_var, nll, zscore — declared, never guessed
```

`TimeSeriesSource` gains `pose_schema() -> PoseSchema | None`, defaulting to `None` — the same
shape of pre-freeze addition D-019 made for `is_frame_indexed()`. A schema is the answer to every
question the nine sites currently ask a string:

- a schema carrying `z` *is* a 3D pose, which retires `pose_roles()` and the `% 3` count;
- `derived` replaces the `coords` config key, which exists for this purpose and which only
  `aol_session_loader` ever passes — a drag-and-dropped EKS file imports all eleven columns per
  body part and pyramids each one;
- `pose_export` and `calibration_worker` take the schema from the loader instead of re-parsing the
  file, so `core/pose_header.py` becomes an implementation detail of the CSV loaders rather than a
  contract three subsystems share;
- a new format — SLEAP, DeepLabCut `.h5`, NWB — is one loader emitting the same schema, and no
  consumer changes. That is the whole point: at the far end, every tracking source looks the same.

**The constraint that decides the timing.** `PointKey.point` is persisted. It is written into the
`.avialfix.csv` corrections sidecar beside each pose file and into the session (D-099). A canonical
point name is a stored identifier, not a display string, so naming it is a one-time freeze:
anything renamed afterwards orphans every correction made before it.

This is therefore cheapest now. D-136's rename affects multi-animal files only, and those could not
be loaded at all before D-136, so no correction can exist against the old names. Single-animal
DeepLabCut and Lightning Pose names are unchanged by it. Adopted before the first multi-animal
session is corrected, the migration is free; adopted after, it needs one.

**Alternatives rejected:** fixing each of the nine sites in place (it leaves nine authorities and
the tenth consumer repeats the bug — rule 15 is about the second authority existing, not about its
current value); putting the structure in `ChannelInfo` (it would carry pose fields through every
ephys and video channel that has no use for them); having consumers call `core/pose_header.py`
directly (it is CSV-shaped, so SLEAP `.h5` or NWB could not satisfy it, and the header would still
be re-read per consumer); keeping `pose_roles()` as the user's declaration (a role says what this
recording *means*, which is a real question, but 2D-vs-3D is a property of the file and the loader
can simply state it).

**Adopted and implemented.** `core/pose.py` holds `PosePoint`, `PoseSchema`, `canonical_name` and
`split_channel`. `TimeSeriesSource.pose_schema()` defaults to `None`; `TrackingLoader` and
`AOLEksLoader` implement it, and they are the only loaders that declare `pose_roles`. The schema
rides on `SourceInspection`, which the import manifest already persists, so a cache hit -- where
the loader is never opened -- still knows what its channels mean.

**There is no compatibility path, by decision.** A pose source that declares no schema is not
routed as a pose: `register_tracking_source` logs and declines rather than falling back to
splitting channel names, and `_has_pose_coordinates` answers from the schema alone. The import
cache version is 5, so any sidecar written before this is re-imported rather than served with a
shape nothing can interpret. This is affordable exactly once -- there is no user base, and no
`.avialfix.csv` can exist against the old names -- and that window is the reason it was done now
rather than behind a migration.

Three behaviours changed with it:

- A Lightning Pose / EKS export dropped on the window imports three channels per body part instead
  of eleven. `derived` is declared by the loader, so the `coords` config key that only
  `aol_session_loader` ever passed is no longer what stands between a user and pyramiding eight
  columns per point that nothing reads. An explicit `coords` still wins.
- `AOLEksLoader.can_open` requires a complete x/y/z triplet on one body part, so a flat 2D file
  with three body parts is no longer claimed as 3D tracking.
- Nine sites became one. The only splitting left is `split_channel`, used by the three consumers
  that genuinely hold a channel name and never a schema -- the overlay's loose readers, the 3D
  view's reader list, and a hand-made marker file's CSV fields -- plus the EKS loader parsing its
  own format, which is where format knowledge belongs.

`core/` stays headless (rule 2); `core/pose.py` is ~200 lines. `tests/test_pose_schema.py` covers
the naming rule, both header shapes, derived-column declaration, the manifest round trip, and that
the names a schema reports address channels the loader actually emits.

---

## 2026-09 · D-141 · Identity flips are accepted events over declared lanes

**Context:** a tracker can exchange two animals, or two keypoints such as left and right wrists, from one frame onward. A point correction cannot express that span.

**Decision:** `SwapGroup` declares lanes, parts, and their pose point names. `SwapEvent` records a frame, two lanes, and either all parts or a selected subset. Events compose in frame order, are accepted only by a user command, and persist beside the recording in `.avialswap.csv`; the session records their count and retains events itself if the sidecar cannot be written.

**Alternatives rejected:** rewriting raw CSV columns on acceptance destroys the model output; storing a correction for every later frame makes undo and provenance unmanageable; animal-only groups cannot repair swapped keypoints.

**Consequences:** undo removes the exact accepted event; a later event can put identities back. A missing or damaged sidecar is reported without refusing to load the source.

## 2026-09 · D-142 · One edit program drives every reader and the CSV export

**Context:** applying swaps independently in the overlay, plots, 3D view, and export could show different identities at the same frame.

**Decision:** `EditProgram` composes accepted swaps with sparse point corrections. `edit_cache` builds a fingerprinted generation under `<file>.avialcache/edited/` for affected channels, and readers switch to that generation. The corrected CSV writer consumes the program's correction and routing data. Raw recording and imported cache arrays remain untouched.

**Alternatives rejected:** paint-time relabeling leaves plot queries and exports raw; duplicating the composition in each consumer creates competing authorities; copying every channel on every edit wastes time and disk.

**Consequences:** a rebuild is a registered worker job. Unaffected channels keep reading the imported cache. A generation may be discarded and rebuilt from the sidecars; pruning touches only generations this module wrote.

## 2026-09 · D-143 · A correction records both its column and its displayed name

**Context:** a point dragged while labels are swapped has a raw column identity and a different on-screen identity. Losing either makes later undo or review misleading.

**Decision:** `PointKey.point` names the raw column the coordinate changes; `shown_as` records the label visible when the correction was made. The sidecar and session carry both, and older sidecars default `shown_as` to the column name. Apply corrections before routing identities.

**Alternatives rejected:** storing only the displayed label would move a correction to another trajectory when a swap is undone; storing only the column would erase what the reviewer judged on screen.

**Consequences:** the Changes list can report both names; the correction follows its raw trajectory through later accepted swaps.

## 2026-09 · D-144 · Flip detection presents evidence for one group and part

**Context:** showing every trajectory in a multi-animal file makes crossings unreadable, while an automatic threshold cannot establish identity on its own.

**Decision:** the Fix Identities panel shows one group and one part at a time, with an all-parts centroid choice. A worker proposes nodes using motion-predicted keep versus swap cost, closest approach, and gap evidence; it never accepts them. A drag snaps to a node and requests an undoable swap through the command bus.

**Alternatives rejected:** auto-applying candidates invents certainty; a separate detector per UI view can disagree about the same event; rendering every body part together obscures the one being judged.

**Consequences:** accepted crossings and candidates have distinct shapes, and a drag off an accepted crossing removes that event rather than recording a redundant opposite swap.

## 2026-09 · D-145 · Export one edited pose copy and show every accepted flip

**Context:** analysis needs one file representing all accepted tracking work. A swap without a point correction is still an edited source and must be exportable and visible.

**Decision:** Export Changes offers one renamed pose CSV per source with either corrections or swaps. It streams each row, applies its raw-column corrections, then permutes all fields of each routed point; scorer names mark the file as edited. The source path cannot be the target path. Accepted flips appear in the Changes list, the Data Streams identity lane, pose plot rows when shown, and a count beside the source; deletion in Changes uses the command bus.

**Comparison view:** View → Play original points readers back to the imported cache without removing edits. It is an undoable session view choice, defaults off, and persists in the `.avv` session.

**Alternatives rejected:** separate swap and correction exports can disagree and ask an analysis to combine them; silently overwriting the recording removes the evidence of what the estimator produced.

**Consequences:** the export reports both edit counts, and a swap-only source offers no retraining set because there are no hand-labelled frames.

## 2026-09 · D-146 · A tracking file that names its camera is imported as that camera's pose

**Context.** Fix Identities stayed greyed out on a session whose 2D overlay was visibly working.
The overlay was working for the wrong reason: `plot_pane.sources_changed` hands every plotted
channel to the video panes as *loose readers*, so a pose file imported as plain channels still
draws dots on the video (D-139). Everything looked right, and nothing knew the file was a pose —
no `PoseSchema`, no identity groups, no correctable points, and a disabled menu item whose tooltip
asked the user to import data they had already imported.

The cause was a default. `BatchImportDialog` offers "Data channels", "3D pose", and "2D pose on
<camera>", and selected the first whenever the import config declared no role. Only
`aol_session_loader` ever declares one, so every pose file opened by drop or File → Open Data
arrived as eighty-one plotted columns unless the user found the role column and changed it.

**Decision.** When the config declares no role and the loader offers `overlay2d`, the dialog
defaults to the camera the file is *named after* — `FrontCam_eks.csv` on `FrontCam.mp4` — or to the
only loaded video when there is just one. Several cameras and no name match keeps "Data channels"
and leaves the choice with the person, which is what the dialog is for. An explicitly declared role
always wins, so a session loader's declaration is never overridden.

The prefix rule now lives in `core/rig_naming.py::match_label` and `aol_session_loader._match_camera`
delegates to it. Two implementations of "is this file that camera's" would eventually disagree
about somebody's recording (rule 15).

**Alternatives rejected:** reading the file's header in the dialog to tell 2D from 3D (file IO on
the UI thread, and the dialog deliberately knows no format by name); inferring the role in
`register_tracking_source` after the import (too late — the channels are already pyramided and
plotted); removing the loose-reader overlay path so a mis-imported pose looks wrong (it would break
D-139, which exists so a hand-made marker file still draws).

**Consequence.** A dropped DeepLabCut or LightningPose CSV whose name carries its camera now
overlays that camera and is correctable, and the identity work applies to it. This reverses the
note in `drop_controller` that "a standalone pose-capable file still needs the user's declaration":
it still does when the file does not say, and the file usually says.

## 2026-09 · D-147 · Tracking presentation is selected per source

**Context.** Routed pose files used to render immediately: a 2D file obscured its camera and a 3D
file occupied the 3D pane, while neither could be plotted for inspection. Hiding a channel in the
source tree only hid a plot row, so it did not control either tracker renderer.

**Decision.** Every routed `overlay2d` or `pose3d` source has independent **Show overlay** and
**Show plot** choices on its sidebar card. **Show overlay** is on by default so all tracking data
is visible initially; **Show plot** is off by default and persisted in its `SensorEntry`. For 2D,
overlay means its assigned camera; for 3D, it means the 3D view (and therefore any reprojection
derived from that view). Plotting is lazy and must not take the legacy loose-reader video-overlay
route. Channel checks select complete landmarks in the visual view and create plot rows only when
**Show plot** is enabled. Each choice is an undoable command.

**Alternatives rejected:** using the global Tracking points overlay (it hides all sources and
cannot expose a source as plots); treating the source tree's channel checks as overlay controls
(they only address plot rows, and a routed pose starts without any); duplicating a second reader
path for plotted tracking (it would broadcast 2D coordinates over every camera).

**Consequences:** sessions schema v11 stores `tracking_overlay_visible` and
`tracking_plot_visible`. The reviewer can remove individual visual sources or opt individual
sources into plots.

## 2026-10 · D-148 · Main window composition has measured boundaries

**Context.** The main-window composition branch merged into mocap with plain-function controllers
still reading many private `MainWindow` fields. The window had 129 attributes, duplicated placement
type names, a deferred wheel/marker import cycle, and legacy job handles alongside JobManager.
The mocap and scientific UX additions also took `main_window.py` above 4 000 lines. D-051 and D-066
protect real Qt slots and instance-level hooks; replacing all forwarding methods with partials
would reopen the recorded worker-thread failure.

**Decision.** JobManager remains the sole owner of worker lifetimes. `VideoLoadState` and
`ImportState` hold queue and capacity state, while `WheelState` and `SessionRuntimeState` hold
transient gesture and session metadata. The two unrelated placement types are `MarkerPlacement`
and `WheelPlacement`. MainWindow coordinates competing marker/wheel gestures, so their controllers
no longer import each other. Rig path helpers accept `RigPathsContext`, which supplies only their
required mappings and callbacks. Menus are built in `ui/menus/`; labels, shortcuts, and
enablement remain attached to live actions. Real MainWindow Qt slot wrappers remain as required by
D-051 and D-066.

`tests/test_controller_boundaries.py` freezes every existing `window._*` controller access at its
current per-module count, caps oversized modules and legacy long functions at their current size,
and rejects controller import cycles. Every new controller/menu module has a 500-line cap and new
functions a 60-line cap. The baseline only shrinks as accesses move behind explicit state or
contexts; changing it upward requires a documented reason in the same review. The final target
for `main_window.py` is under 1 000 lines, with further narrow contexts and widget builders
needed to get there.

**Alternatives rejected.** Qt slot mixins and partial-bound signal connections remain rejected by
D-051. A mechanical conversion of every controller to an object would change signal ownership and
instance-level extension points in one step; migrate a bounded responsibility with its tests
instead. Duplicate worker registries are unnecessary because JobManager already exposes active
jobs for cancellation and shutdown.

**Consequences.** The private-access baseline makes remaining design coupling visible and prevents
growth, but does not make every controller independent of `MainWindow` yet. This is a measured
intermediate boundary, not completion of the line-count target.

## 2026-10 · D-149 · Physical props separate fixed structure, material motion, and evidence

**Context.** D-113 correctly models one running wheel, but a belt, a ball, and a horizontal ladder
do not share its bar geometry or its scalar rotation. Naming them all wheels, or generalizing
`EncoderBinding.turn()` to every object, would produce convincing but false animation.

**Decision.** A physical prop has fixed structure in a calibrated frame, a kind-specific map from
material coordinates and motion state to world coordinates, and separately recorded evidence.
Wheel motion is axial angle, belt surface motion is signed travel along a declared direction,
ball motion is 3D orientation, and a ladder is static. Ladder geometry is the ordered set of
individual user-clicked points or rung ends. No equal pitch, common height, missing rung, or rail
is inferred from its name: regular and irregular steps use the same evidence model. A one-camera
click stays a 2D observation until calibrated multi-view evidence locates it in 3D (D-116).
A moving surface need not move its support geometry. Each sensor mapping states its units and
observability; one scalar never determines a ball's full orientation. Unknown motion is reported as
unknown and never filled by an assumed animal trajectory. Fit residuals, ambiguous alternatives,
user checks, and raw clicks remain
inspectable; an accepted model requires an explicit command. The plugin may offer apparatus hints
but cannot silently accept one (D-113, D-132).

**Compatibility.** Existing wheels keep `Wheel`, `SetWheelCommand`, their Wheels editor and
`.wheel.toml` semantics during the migration. A general Props inspector may contain that editor;
only after the new action and surfaces work end to end may it replace the current label. New kinds
use versioned, kind-tagged `.prop.toml` sidecars in `pose-3d/`, with tombstones on removal.
The `.avv` session holds references and presentation state, not duplicate measurements. Both
suffixes are reserved from source loaders. Motion samples use the existing TimeMap and the shown
frame's presentation time (D-113, D-124, D-131). All visible edits use the command bus, all
overlays are registered, and long fits use `_run_job` (rules 11, 13, 14).

**Alternatives rejected.** A universal angle or speed field loses ball orientation and static
apparatus. A single rigid transform for the whole prop moves a belt's frame with its surface.
A free-form dictionary of shape-specific parameters would hide units and unobservable degrees of
freedom from mypy and from the review panel. Rewriting wheel files into a new schema on read would
alter accepted evidence without a user command.

**Consequences.** The typed core model can be tested against synthetic ground truth for all four
kinds. Each kind still needs its own placement, fitting, validation, and renderer. The detailed
slices and app acceptance criteria are in `PHYSICAL_PROPS_PLAN.md`.

The first UI slice adds one Props tab, one registered camera layer, and discovery calls at video
and pose import. This deliberately raises D-148's reviewed ceilings for `MainWindow.__init__`
(565→569 lines), the window (3991→4001), and the affected import, video, and session controller
functions/lines by only their routing calls; prop editing and persistence live in separate modules.

## 2026-10 · D-150 · Stimulus-grid playback speed scales source time, not output frame rate

**Context.** A 230 fps source exported at 30 fps and 1x keeps real time, so the comparison MP4
shows only about every eighth source frame. Reinterpreting the source's nominal fps as 30 would
silently alter its accepted camera/TTL alignment. Exact nominal sample times can also fall a few
microseconds before rounded source PTS, repeating one frame while skipping the next.

**Decision.** The stimulus-grid dialog offers the player's speed presets and a precise custom
rate, separately from output fps. One speed scales the shared master-time clock for every camera
and the TTL cursor. The output duration is the selected source window divided by that speed; at
1x, the default two-second source window remains a two-second MP4. For speeds below 1x, each
output frame samples the middle of its source-time presentation interval. At 1x, it retains the
existing exact-start seek. Each camera tile uses the frame selected at that same sample time. The
final source frame remains available through its estimated presentation interval,
bounded by recent positive PTS spacing rather than stopping at its start timestamp.

**Alternatives rejected.** Changing the encoded fps alone changes file cadence but cannot reveal
source frames skipped by real-time sampling. A separate speed per camera would break the shared
master-time comparison. Sampling slow-motion frames exactly at nominal source-frame boundaries
loses frames when the container rounded those PTS upward.

**Consequences.** A 230 fps source window can show every frame in a 30 fps MP4 at about 0.130435x;
the output lasts about 7.67 times as long. A ground-truth PyAV fixture checks every requested frame
index, output cadence, and duration, and the app-action test checks that the dialog speed reaches
the registered export worker.

## 2026-10 · D-151 · Stimulus-grid exports cap composite frame rate

**Context.** Merging every source transition made a 230 fps camera produce hundreds of composite
frames per second, even when the comparison only needed a moving cursor and a representative view
of each camera. Encoding and rendering every transition made exports slow and produced larger files.

**Decision.** The dialog's cursor update rate is also the maximum composite output rate (default
10 fps). Merge mapped camera-change candidates with cursor ticks, but emit no composite frames
closer than the configured rate permits. At each emitted timestamp, every tile samples its latest
camera frame through the accepted TimeMap. Preserve the selected, potentially variable timestamps
and explicit packet durations, without B-frames; omit source transitions that fall between emitted
times. Playback speed scales source time, so slow motion can retain more transitions when they fit
the selected output rate. Keep the final packet duration at the selected window boundary.

**Consequences.** A 230 fps source at real time is sampled at no more than the chosen composite
rate; setting 30 fps and about 0.130435x can represent its roughly 30 output-frame-per-second
slow-motion sequence. Output remains VFR-capable, but no longer promises every source frame.
Ground-truth tests cover rate-capped real-time sampling, slow-motion retention, offsets, packet
timestamps, and durations. The published demo still goes through the application's export action.

## 2026-10 · D-152 · Stimulus-grid exports omit frame-number badges

**Context.** Frame-number badges are redrawn over camera pixels on every composite frame. They
consume render time and obscure footage, while the camera row names and event column labels already
identify the comparison layout.

**Decision.** Keep camera rows and event columns one pixel apart. Do not burn frame-number badges
or other changing text over the camera tiles. Keep camera names in the left gutter, event labels
above their columns, and the moving cursor in the shared trace/ruler area. Missing coverage retains
its centered No Footage label.

**Consequences.** The composite avoids per-frame badge painting and leaves the video tiles clear.
The generated MP4 and tests cover the remaining labels and camera imagery.

## 2026-10 · D-153 · Stimulus-grid columns follow camera aspect ratio

**Context.** The physical column gap is one pixel, but fixed 16:9 cells leave wide horizontal
letterbox bands around 4:3 camera footage, which look like gaps between event columns.

**Decision.** Use each camera's coded aspect ratio for its row height, with a shared column width
across the grid. Fit each camera without cropping or stretching. Keep the physical row and column
gap at one pixel.

**Consequences.** Mixed-aspect camera rows have different heights, but event columns remain aligned
and neither horizontal nor vertical letterbox bands separate the video tiles.

## 2026-10 · D-154 · Physical props share one editor and sidecar

**Context.** The first physical-props slice kept wheels in a separate Wheels tab and treated
`.wheel.toml` as authoritative, while ladders used the new Props inspector and `.prop.toml`. That
split leaves belt and ball unable to share the user's prop workflow and gives each kind a separate
file authority.

**Decision.** Wheel, belt, ball, and horizontal ladder use one Props inspector with a kind selector
and kind-specific fields. A kind-sensitive Add control inside Props is the only entry point for
wheel placement; there is no separate Add Wheel menu or toolbar action. The proven wheel
placement/review flow remains intact as the Wheel page inside that inspector. Every new or edited
prop writes a versioned, kind-tagged `.prop.toml` record.
Existing `.wheel.toml` files are read-only import input: they are never rewritten, moved, or removed.
A generalized active record or tombstone takes precedence over a same-named legacy wheel. All
visible edits remain inverse document commands, and overlays remain registered. Missing or
unobservable motion stays explicitly unknown.

**Alternatives rejected.** Keeping separate editor tabs and authoritative formats preserves the
split the shared inspector is meant to remove. Rewriting old wheel files in place risks accepted
evidence. Universal angle/speed fields lose the belt's signed travel and the ball's 3D orientation.

**Consequences.** `wheel_file` imports old wheel files but new mutations use `prop_file`; the wheel
model and fitting/controller logic remain specialized. Belt/ball geometry declarations and static
guides are integrated, while sensor binding and later-frame motion verification remain future work.
This supersedes D-149's wheel-format/editor compatibility boundary only; its mathematical and
evidence rules remain in force.

**Status.** D-155 supersedes this decision's read-only `.wheel.toml` import allowance.

## 2026-10 · D-155 · Physical props have no legacy wheel-sidecar reader

**Context.** D-154 kept `.wheel.toml` discovery as a read-only bridge while new wheel mutations
used `.prop.toml`. That still leaves two recognized persistence formats and keeps a second parser,
suffix filter, tombstone interaction, and name-collision rule in the app.

**Decision.** `.prop.toml` is the only supported physical-prop sidecar. The app does not discover,
read, migrate, rewrite, or delete `.wheel.toml` files. All four prop kinds, including wheels, use
versioned kind-tagged `.prop.toml` records. Existing old files remain untouched on disk.

**Alternatives rejected.** Keeping a read-only importer still maintains a second format and a
parallel reader; automatic conversion would write to user data without an explicit request.

**Consequences.** The wheel-specific codec handles tables embedded in `.prop.toml`; wheel discovery
filters generalized prop records only. This supersedes D-154's legacy import allowance and D-113's
wheel-specific sidecar path, while preserving wheel click, fit, binding, and verification evidence.

## 2026-10 · D-156 · One accepted prop store and one sidecar job path

**Context.** Moving wheel records to `.prop.toml` still left a separate wheel store,
reader job, and synchronous wheel writer. Two discovery jobs could race to adopt
the same name, and a wheel save could perform file IO on the UI thread.

**Decision.** `PropStore` owns all four accepted kinds. `WheelView` filters that
store for the existing wheel fitting and drawing code without holding another
copy. Every prop mutation queues the same `PropsApp.persist` background writer,
and video and pose registration call the same `PropsApp.adopt` reader. The
wheel-specific module only encodes and decodes tables within `.prop.toml`.
Names are reserved across kinds without case distinctions, matching the filesystems
on which two names differing only by case would share a sidecar path.

**Consequences.** One name namespace and one read/write queue determine prop
state and persistence. The former wheel file controller, worker, and store are
removed; the wheel gesture, fit, encoder checks, and registered overlays remain
kind-specific. Existing `.wheel.toml` files remain untouched and unsupported.

## 2026-10 · D-157 · Belt and ball motion use explicit sampled evidence

**Context.** Fixed belt paths and sphere guides were visible, but moving their
material from an unqualified scalar would claim information the source did not
provide. The same displayed video frame can cover many master-clock times.

**Decision.** A belt moves an identified path mark only after the user declares
travel direction, reference distance, displacement channel, and positive distance
per reading unit. A ball rotates an identified surface direction only when four
distinct quaternion components from one loaded source have a synchronized sample.
The ball mark is entered as a world direction on the reference frame; later
orientation applies `q(t) × inverse(q(reference))` to that direction.
Both sample the current and reference readings through the plot row's live TimeMap at each
displayed frame's presentation time, keeping the identified mark anchored on its reference frame
after an alignment edit. They hide moving marks outside source coverage or inside observed
timestamp gaps. A later-frame verification click
records the real camera pixel, displayed frame, source readings, and pixel residual;
it never silently changes a binding. Geometry, bindings, and checks remain in the
single prop store and `.prop.toml` sidecar, with document commands for every edit.

**Consequences.** Static support guides remain usable without motion data.
A scalar ball encoder and a belt lacking direction remain underdetermined.
Visual-only displacement and multi-landmark orientation can be added later as
distinct evidence adapters without changing the prop store's authority.

## 2026-10 · D-158 · The categorical cycle drops yellow and is six colours

**Context.** D-094 chose Okabe–Ito for colour-blind separation and lifts it
uniformly on dark surfaces. On the light plot canvas its yellow reaches 1.1:1
contrast as a 1.4 px trace, and orange and sky blue about 1.8:1. Darkening each
colour to 3:1 takes the worst pair under deuteranopia to 0.017, far below the
0.04 floor; a uniform darkening keeps separation but leaves yellow below 1.2:1.

**Decision.** Yellow leaves the cycle, as black already had, because it is a
fill colour rather than a line colour. `OKABE_ITO` is six colours and
`MARKER_COLOR_COUNT` follows it, so the colour-vision-safe palette and the hue
wheel repeat at the same index. The worst pairs are unchanged on a light
surface (0.084 protanopia, 0.094 deuteranopia, 0.091 tritanopia) and stay above
the floor on a dark one. The tests that evidence D-094 keep measuring the
wheel at the seven hues it was decided against.

**Consequences.** A trace or marker with colour index 3 and above shifts by
one colour. Nothing persists a resolved colour, so no session file changes.
Orange and sky blue remain under 3:1 on the light canvas; that is the price of
keeping the separation, not an oversight.

## 2026-10 · D-159 · Timeline coverage spans are tints with solid ends, and data has its own hue

**Context.** D-079 left video and data coverage on the accent and the `Link`
role. `Link` is the accent at another lightness, so the two coverage rows
differed only in how light one blue was. Once the accent came from the
platform's real `Accent` role instead of its dimmed selection tint, two
near-opaque full-width blue bands became the loudest thing on screen.

**Decision.** Data coverage takes its own hue, a sixth of a turn back from the
accent (forward when that lands on the defect red), with lightness solved
against the surface like every derived lane. It stays clear of the messages
lane and both loop pins for any accent. Coverage and annotation ranges are
filled as a tint of their colour, with the colour at full weight in a 2 px cap
at each end, because where a span ends is what a coverage row says.

**Consequences.** Video coverage still follows the user's accent exactly. The
lanes stay labelled, so no lane is told apart by colour alone (rule 17).


## 2026-10 · D-160 · Everything derived lives in one per-user cache folder; sidecars use `_`, not `.` — amends D-004, D-099, D-112, D-141, D-149, D-155

**Context.** The cache was a `<file>.avialcache/` directory beside every source, so a recording
folder filled with derived data, and clearing it meant finding every one by hand. A large session's
accepted sync mappings were written to `<session>.avv.avialcache/`, which is named like cache but
which the session will not open without. Hand corrections, identity swaps, custom markers and prop
records used compound extensions (`pose.csv.avialfix.csv`, `x.custom_markers.csv`,
`wheel.prop.toml`) that tools disagree about. AvialSync has no installed users yet, so there is no
old layout to migrate.

**Decision.** Ask of every file: *if it were deleted, could AvialSync rebuild it exactly from files
that still exist?*

- **Yes → cache.** One per-user folder, as desktop media tools keep derived data: macOS
  `~/Library/Caches/avialsync`, Windows `%LOCALAPPDATA%\avialsync\Cache`, Linux
  `$XDG_CACHE_HOME/avialsync`; `AVIALSYNC_CACHE_DIR` overrides it. One entry per source,
  `sources/<file name>-<16 hex of sha256(normcase(abspath))>/`, so a file has one entry however it
  arrived, holding the pyramids, a video's frame-timestamp table and the `edited/` generations.
  Staging (`.tmp-*`) and backups sit in the same `sources/` folder, so a commit stays a rename.
- **No → beside the data or the session.** Corrections `pose_csv_avialfix.csv`, swaps
  `pose_csv_avialswap.csv` (the source's full name, dots made underscores, then a tag — the full
  name still keeps `a.csv` and `a.h5` apart), markers `<stem>_custom_markers.csv`, props
  `pose-3d/<name>_prop.toml`, accepted sync arrays in `<session>_avv_sync/` beside the `.avv`.
- **Exports and proxies** stay where the user put them: rebuildable, but files they asked for and
  open themselves.

Every entry carries `source.json` (`format: avialsync-cache-entry/1` and the source path). Removal
goes through `core/cache_store` only, which deletes a directory only when it is directly inside
`sources/`, is not a symlink and carries that record, and renames it to `.trash-*` before deleting
so a file Windows holds open leaves the entry whole. **File → Cache** offers *Delete Cache for This
Trial* (every entry whose source lies in the deepest folder holding the loaded sources, falling
back to the sources themselves when that folder would be a root or would contain the home folder),
*Delete All Cache* and *Show Cache Folder*. A loaded trial is captured, closed, emptied and restored
in place, still dirty if it was, without discarding the recovery snapshot; both deletions wait for
background jobs to finish.

**Alternatives rejected.** A per-dataset `.avialsync/` folder (the `.git` model): a trial assembled
from two drives has no one root, and data folders still fill with derived files. A content-hash
entry name that survives moving the file: it needs a read of the file to find its entry, and makes
"this trial's cache" ambiguous when one file is copied into two trials. A confirmation dialog before
deleting: nothing the user made is in the cache (rule 10).

**Consequences.** A data folder holds only the recording, the user's sidecars and their sessions.
Copying a folder to another machine no longer carries its cache; the first open re-imports. Moving a
file is a cache miss and leaves an orphaned entry until the user deletes the cache. Folder scanners
no longer special-case `.avialcache`, and any such directories left from development builds are
ignored and must be removed by hand. The test suite points `AVIALSYNC_CACHE_DIR` at a temporary
folder in `conftest.py`. Do not add a second code path that deletes from the cache root, and do not
put anything a user made into it.

---

## 2026-10 · D-161 · A typed wheel radius several times off the clicks gives way to them — amends D-123

A wheel was again drawn as a thin rod: 12.5 cm typed against an mm calibration, clicks implying
180.2, 1342 % apart. D-123 let the typed radius give way only when it produced no plausible fit,
but with long bars in the image the wrong-units fit reprojected at 22.6 px, inside `fit_issue`'s
5 %-of-bar-length tolerance, so it won and the panel only warned. `fit_labelled` now also skips a
typed-radius fit whose implied radius is more than `_CONTRADICTION_FACTOR` (2×) larger or smaller,
and moves on to the clicks' own radius. Click noise moves the implied radius by tens of percent;
wrong units move it by 10×, 100× or 1000×. A typed radius within 2× still wins whenever it fits,
as D-113 and D-123 intended. If nothing else fits, the contradicted fit is still drawn (D-123).
A wheel saved before this keeps its stored fit until a wheel field changes and re-fits it.

---

## 2026-10 · D-162 · Prop geometry edits preserve visual observations

Editing a belt's declared support path or a ball's declared centre, radius or units keeps every
raw, named camera click. Visual positions and orientation are derived on demand from those clicks
against the current geometry and calibration, so a corrected declaration can recover a track
without re-clicking. A stereo mark off the belt path or sphere is reported as a geometry mismatch;
camera views that disagree and ambiguous marks get distinct explanations. Motion stays unknown
where evidence and declared geometry disagree. The app does not move a declared path or sphere to
fit one mark: a single belt mark cannot recover the path, and three ball landmarks do not uniquely
determine a sphere. Sensor-derived checks still clear when their geometry changes.

---

## 2026-10 · D-163 · A treadmill belt is a measured two-roller loop

**Context.** A generic polyline can display a belt, but straight chords through the two ends
give the wrong material distance and omit the animal-facing surface and roller wraps. The
[horizontal ladder task](https://pmc.ncbi.nlm.nih.gov/articles/PMC2796662/) places rungs along a
level walkway; [belt-drive geometry](https://mechanics.ju.se/MachineElements/belts.html) describes
the two straight tangents joined by wrap arcs.

**Decision.** A new treadmill belt records two level roller centres, one radius, measured width,
and a top direction perpendicular to the centre line. Its centreline has two straight runs of
length `L` and two semicircles of radius `r`, giving exact loop length `2L + 2πr`. Material marks
and stereo-click fitting use this analytic path. The viewer tessellates the same path into a
measured-width mesh; sampling never sets the motion distance. Direction and lap counts remain
explicit motion evidence. Old vertex-path belts keep their original interpretation and editing
mode, and their saved files are not silently changed.

**Alternatives rejected.** A four-corner rectangle invents sharp belt turns at the rollers. A
sampled polyline as the motion authority changes loop length when display resolution changes.
An arbitrary strip around a path has no measured width or surface orientation.

**Consequences.** The new optional `[belt.rollers]` sidecar section records these measurements;
the existing vertex list remains as a display and compatibility record. Changing roller geometry
clears sensor bindings but retains raw visual clicks for a fresh fit. The default belt editor uses
two rollers. The legacy path choice remains for apparatus that cannot be represented by equal
rollers. The usual ladder example and documentation show a horizontal rung walkway; individual
clicked heights remain measured facts.

---

## 2026-10 · D-164 · Ladder supports and irregular places are declared

**Context.** A horizontal ladder's rungs are held by side rails or a central beam, and the places
where the walkway departs from its pattern (a missing, raised, lowered or shifted rung) are what an
experiment cares about.

**Decision.** `Ladder.support` is `none`, `side_rails` or `centre_beam`. Bars are drawn through the
rungs (`core/ladder_support.py`): rails join same-side rung ends, paired so they do not cross; a beam
joins step middles. A gap appears where an end is unknown in that space. Bars are dashed in camera
views because they are drawn between clicks. `LadderStep.irregular` is a closed tag set; the clicks
remain the geometry, and the tag is shown as text beside the label.

**Alternatives rejected.** Fitting rails as straight lines would hide a bent rail.

**Consequences.** Sidecars gain an optional `[ladder] support` and `[[step]] irregular`; older files
read unchanged.

---

## 2026-10 · D-165 · Regular rungs may be extrapolated; belts are placed from four clicks, in 3D or one view

**Context.** Clicking every rung of a long regular ladder is slow, and most rigs film the apparatus
from a side camera that may have no stereo partner or calibration. The user measures the apparatus
with a ruler; the clicks only need to say where it is. This amends D-149's rule that rungs are never
generated from a pitch, at the project owner's request.

**Decision.** A `RungPattern` names two clicked neighbouring rungs and a total rung count. In each
camera the four rung ends fix a homography from rung coordinates to that image
(`core/plane_view.py`), so extrapolated rungs have correct perspective from a single, uncalibrated
view; in 3D the rungs repeat the two rungs' mean spacing. Extrapolated rungs are labelled estimates,
drawn dashed, never stored as clicks, and a clicked rung within 0.3 spacings of one replaces it.
Support bars then follow the walkway order. A belt is placed from four clicks: in 3D, the top run's
corners (two near each roller, each in two calibrated cameras) fix the top plane, facing the
cameras, the run, the width and the middle, and the measured centre distance and radius set the
size (`rollers_from_corners`); without a typed centre distance the clicked span stands in. In one
camera, both roller hubs and the top above each are four known points of the side plane, so a
`BeltSideView` maps the measured profile into that view without calibration. A one-camera belt is
not placed in 3D, draws only in its own view, and tracks a mark from one click per frame through
the inverse map.

**Alternatives rejected.** Fitting a straight row of rungs to image pixels ignores perspective.
Assuming a one-camera belt lies at some depth would invent a 3D placement no evidence supports.
Using the clicked span as the roller distance when a measurement exists trades a ruler for a
click.

**Consequences.** Sidecars gain `[ladder] pattern_first/pattern_second/rung_count`,
`[[belt.corner]]` click tables, and `[belt.side_view]`; older files read unchanged.

---

## 2026-10 · D-166 · Overlay labels are placed by one layout, after the geometry

**Context.** Prop, wheel and 3D labels were each drawn at a fixed offset from their mark. Clustered
marks (a belt's corners, a rung's ends, a wheel's clicks) produced overlapping text, and labels near
the top of a frame landed under the pane's file name and timing readout.

**Decision.** `ui/label_layout.LabelLayout` places every overlay label after its drawing's
geometry: a small pill in the mark's colour on a dark translucent backing, tried at positions
around the mark (nearest first, right and above preferred), kept inside the visible picture, clear
of other labels, marks, and the pane's name, timing and zoom chrome, and preferring the fewest
crossed lines on a coarse occupancy grid. A label placed beyond the first ring keeps a faint leader
line. When every ring is taken, a bounded search finds the nearest free spot (a few per paint, so
a dense frame stays fast); only then is the least-crowded position used rather than hiding the
name. An extrapolated run is captioned at its first and last estimate only. Saved
placement points are drawn as uncaptioned marks (`UNNAMED`); they are named only while being
clicked. A clicked and a projected mark share one name and differ by solid versus dashed outline.

**Alternatives rejected.** Hiding colliding labels loses the name of a click. A force-directed
layout is not deterministic from paint to paint, so labels would jitter while scrubbing.

**Consequences.** `draw_props` and `draw_wheel_clicks` accept the picture bounds and chrome to avoid;
the wheel placement cue moves to the bottom of the picture.

## 2026-10 · D-167 · Every button that reaches a command is that command's action; literals are gated wherever they are shown

**Context.** Phase 7 made the live `QAction` the one authority for a command's label (rule 15,
D-092), naming "Open Video(s)…" against "Open Videos" as the case it existed to end. The sidebar's
Open Files group kept three plain buttons with their own text; the empty state wrote a third
spelling, "Open Sensor / Ephys Data…"; the plot header's "Reset plots" and View's "Reset Plot Zoom"
were one Ctrl+0 command under two names; and Reset Session existed only as a sidebar button, so
the menu bar, the command palette and the shortcut editor could not reach the most destructive
command in the application. Separately, the translation gate scanned setter calls only, so 77
literals handed to widget constructors, combo entries and form rows sat unwrapped while
`translatable_ratio` read 100 % (INTERFACE_DESIGN_PLAN F-18 – F-21).

**Decision.**
* Open Files and the empty state's two open buttons are `ActionButton`s on File's actions. File
  gains **Reset Session** (undoable, unconfirmed, as UX_FOUNDATIONS WP-2 settled), and the sidebar
  button is that action.
* The plot pane owns one **Reset Plots** action; its header button and View show the same object.
  "Open Video(s)…" becomes **Open Videos…**.
* A renamed action keeps the shortcut-override id its old label produced, pinned in its `av_id`
  property beside the rename, so a remapped shortcut survives (`file_open_video_s`,
  `view_reset_plot_zoom`).
* `i18n.untranslated_calls` also scans the first argument of `QLabel`, `QPushButton`, `QCheckBox`,
  `QRadioButton`, `QGroupBox`, `QToolButton`, `QAction` and `QMenu` constructors and of `addItem`
  and `addRow`. A string with fewer than two letters ("✕", "—", "00:00:00.000") is a glyph, not
  text, and is not counted. All 77 found are wrapped.
* The settings store is opened only through `ui/app_settings.app_settings()` (Phase 9 DS-0); the
  layout state still kept outside `core/settings_schema.py` (splitters, collapse flags, the
  inspector page, recent files) is mechanical rather than a preference and stays where it is.

**Alternatives rejected.** Keeping the sidebar's request signals beside the actions would leave two
paths to one command. A table mapping new ids to old ones is the second naming place D-092 forbids;
the pin sits on the action. Wrapping glyphs would put untranslatable strings in every catalogue.

**Consequences.** `SidebarPane.open_video_requested`, `open_sensor_requested`,
`reset_session_requested`, `EmptyState.open_videos_requested`, `open_data_requested` and
`PlotHeader.reset_requested` are gone. A button's text can no longer be asserted on a standalone
panel without installing an action first.

---

## 2026-10 · D-168 · Interface spacing and button roles come from shared tokens

**Context.** The interface design audit found inconsistent spacing and no visible hierarchy between the next action, incidental tools, and destructive commands (F-24). Theme stylesheets would pin colours and change widget rendering.

**Decision.** `ui/design_tokens.py` owns spacing, density, type, and control roles. Buttons default to secondary; each surface marks at most one primary action. Tool buttons use an icon with the action name in the tooltip and accessible name. Destructive controls use a removal or reset shape and the palette's error colour. `apply_role` uses native button properties, fonts, and palette-aware icons, never a stylesheet. Application font scaling also scales spacing tokens. Role assignment does not move a control or change its command.

**Consequences.** A window-level role inventory can check that every button has a declared role and that each surface has at most one primary. Future controls use the same helper.

---

## 2026-10 · D-169 · AvialSync owns its small interface glyph set

**Context.** Close, information, remove, playback, and zoom controls used different character and platform glyphs (F-10, F-23). The glyphs varied across operating systems and did not all remain legible across themes.

**Decision.** Use original 24-unit SVG drawings for the interface glyphs, distributed as Python package data in `ui/icon_glyphs.py` and licensed AGPL-3.0-or-later with AvialSync. `ui/icons.py` re-inks each drawing from the button palette and refreshes it on appearance changes. No third-party icon dependency or external asset path is required.

**Consequences.** The wheel and PyInstaller bundle carry the same icon definitions as source installations. Glyph-only controls retain a tooltip and accessible name.

---

## 2026-10 · D-170 · Playback, coverage, and status each have one home

**Context.** At 1280×800, five full-width control strips below the videos leave too little height for plot rows (INTERFACE_DESIGN_PLAN F-01–F-06). Loop and rate controls sit in the Data Streams header, away from Play; application status is there as well, while the status bar only reports jobs. The bare seek slider does not show available coverage.

**Decision.** The plot controls and time span share one row. Data Streams keeps its header and coverage lanes, with no playback or application status controls. The transport orders jump and frame controls, Play, editable time, a coverage-aware scrubber, end time, loop controls, and rate. The status bar owns a `StatusLine` beside the activity area; `Transport.set_status` and `status_text` remain forwarding APIs for existing callers. This amends D-126's bottom-row placement while retaining its video toolbar placement. The scrubber caches its coverage, annotation, and loop painting; cursor ticks only move its handle.

**Consequences.** Tests that pin the old geometry are amended to assert the new ordering and the same signals. Existing seek, stepping, and timeline mapping semantics stay the same.

---

## 2026-10 · D-171 · Data Streams lanes have a density and a visible-row cap

**Context.** The Data Streams overview expands a few lanes to fill the space offered by the splitter, while a crowded session compresses rows until labels and evidence become hard to inspect (INTERFACE_DESIGN_PLAN F-07).

**Decision.** Each lane's height follows the application font plus the shared density spacing token. Compact is the default. The overview keeps its complete lane list at that height; a vertical scroll viewport shows up to the configured number of lanes. Compact defaults to ten visible lanes, so four videos and six data sources fit without scrolling; comfortable defaults to eight. Density and each density's row cap live in the settings schema. Labels elide inside their gutter and reveal their full text on hover. Coverage spans retain their tinted bodies and solid 2 px end caps in both themes.

**Consequences.** More lanes remain accessible by vertical scrolling without squeezing the rows or expanding the bottom area indefinitely. Changing font size or density recalculates lane height without changing timeline time or evidence.

---

## 2026-10 · D-172 · The inspector is a page rail; Tasks opens from the status bar

**Context.** Six text tabs shared a 280 px inspector and elided to "Sour…", "Mess…" and "Tas" (INTERFACE_DESIGN_PLAN F-13); resizing the window made it worse, and there was no keyboard or palette path to a page other than clicking its tab.

**Decision.** The pages are Sources, Values, Messages, Changes and Props, in that order, chosen from a vertical rail of icon-and-label buttons (`ui/inspector_nav.py`). The rail is as wide as its widest label, so no name elides at any font size, and it scrolls vertically when the window is too short rather than cropping a button or raising the window's minimum height. Up and Down move between pages; View → Inspector holds one live action per page, so the command palette reaches each. The page is persisted by name under the `inspector/page` setting; the pre-rail `inspector/tab` index is still read once. Tasks leaves the inspector for a status-bar tool button beside the activity area whose popover hosts the same `JobsPanel`.

**Alternatives.** Scroll arrows on a `QTabBar` still elide one title and hide the rest; a combo box hides every page but one.

**Consequences.** `InspectorNav` keeps the `QTabWidget` calls callers used (`addTab`, `currentIndex`, `setCurrentWidget`, `tabText`), so workspaces and screenshot tools are unchanged apart from Tasks, which is captured as a popover.

---

## 2026-10 · D-173 · One decimal separator: the full stop

**Context.** Under a decimal-comma locale the offset spin boxes read "0,000000 s" while plot axes, readouts, the OSD and the master time read "0.5" (INTERFACE_DESIGN_PLAN F-30). Qt widgets formatted with the system locale; everything formatted in Python used a full stop.

**Decision.** Every number AvialSync shows or accepts uses a full stop and no digit grouping. `ui/time_format.apply_number_locale()` makes a C locale with `OmitGroupSeparator` Qt's default before any widget exists, so spin boxes and validators agree with pyqtgraph and the Python-formatted readouts. Translation still follows the system language. File I/O is unchanged and stays locale-independent; the import wizard still parses decimal-comma data files.

**Not done.** DS-10 step 3 proposed fewer decimals on offsets for low-rate sources. `QDoubleSpinBox` rounds its stored value to the decimals it displays, and it is the one authority for an applied offset, so trimming display precision would round accepted sync offsets. Offsets keep six decimals.

**Alternatives.** Following `QLocale` everywhere means overriding pyqtgraph's tick strings and every f-string readout, and mixing separators in text the user copies from the window.

---

## 2026-10 · D-174 · Video pane chrome: one header line, a declared label contract, picture-shaped panes

**Context.** The OSD was a four-line block that clipped at three cameras, the camera name and OSD overlapped on narrow panes, a single camera sat small in a black field, and the D-166 label layout found the chrome to avoid by looking widgets up by attribute name, so renaming one would silently put labels back under the header (INTERFACE_DESIGN_PLAN F-08–F-12, F-35).

**Decision.**
- `VideoPane.chrome_rects()` is the contract `PaintCanvas._label_area` reads: the visible name and OSD, and the zoom tools' rectangle **always**, shown or not, so labels never move when the tools appear.
- One header row: the camera name elides first; the OSD is one line, time and frame (`compact`), or the previous block (`full`), chosen by the `overlays/osd_detail` setting. Hiding it stays with the registered `camera.osd` layer.
- Snapshot, Fit All Videos and Fullscreen are glyph `ActionButton`s on their menu actions (`ActionButton.set_icon_only`), which retires D-126's exception for two plain buttons. "Toggle Pane Fullscreen" is renamed "Fullscreen". The zoom tools drop their duplicate "+"/"-" text and stay raised buttons, because a flat glyph over video has no ground of its own.
- One or two strip cameras are sized to their pictures' combined aspect through the grid's margins and column stretches; three or more, the NxN grid and fullscreen fill their cells as before. Panes take width by stretch only.
- **Stated exception (F-35):** chrome painted over video keeps its fixed white-on-translucent-black stylesheet, because the picture behind it, not the theme, decides what is legible. It sets no font weight and no other chrome uses it.

**Alternatives.** Painting the header text instead of labels would remove the stylesheet but duplicate eliding and accessibility the labels already have.

**Consequences.** A snapshot caption always carries the full readout, formatted by the same `format_video_osd`, whatever the pane shows.

---

## 2026-10 · D-175 · Compact source cards; one Open button; Reset Session apart

**Context.** Every source card showed its offset and drift spin boxes expanded, a sensor card printed a temporary directory's full path, and the Open group stacked Open Videos, Open Sensor/Ephys Data and Reset Session with equal weight (INTERFACE_DESIGN_PLAN F-19, F-25, F-26). A 4-camera, 12-file session filled the page with spin boxes.

**Decision.** A card's header holds visibility (videos), a kind glyph, the eliding name with the full path in its tooltip, the quality badge, and one `⋯` overflow: Properties, Copy details, and Remove last, after a separator, with the bin glyph. Offset and drift sit behind a Timing disclosure that shows both values inline while closed; it wraps the card's own spin boxes, so they remain the one authority and an offset drag is still one undo command (D-087). Paths show `…/folder/name`. The Open group becomes one split button whose click runs File → Open Videos… and whose arrow lists the File menu's open actions (the same QActions); Reset Session moves to a separate session overflow beside it, marked with the danger reset glyph, and stays in File.

**Alternatives.** A collapsible whole card hides the badge; a second row of text buttons for Remove keeps the equal weight F-24 objected to.

---

## 2026-10 · D-176 · Guided flows share one step panel; empty pages say what fills them

**Context.** Wheel placement showed about twelve equally weighted buttons and a paragraph of instructions; the props header was four unlabelled controls; Props, Changes and Tasks had no empty state; inspector pages scrolled sideways by policy (INTERFACE_DESIGN_PLAN F-14–F-17).

**Decision.** `ui/step_panel.StepPanel` is the one layout for a guided flow: title and "Step n of m", one sentence of instruction, at most one primary action, a short secondary row, the flow's own controls, an overflow for rarely used and destructive choices (destructive last, with the bin glyph), explanation behind More…, and a Learn more link to the user guide (`about.docs_url`, built on `[project.urls]`). Flows keep their widgets and signals; an overflow entry triggers the flow's own button and follows its enablement, so the flow still decides what is possible. Wheel placement is the first flow: Next Point is primary; Undo Click, Go to Frame and Done Labelling are secondary; Flip Side and Discard Clicks are in the overflow; the legend and projected-mark note are behind More…. Pages that can be empty say what fills them and offer that action. Text wraps to the page; horizontal scrolling remains only as the backstop.

Ladder, belt and ball editors, identity review and the alignment dialog use the same panel; the props header is labelled Kind · Saved · New. Values, Messages, Changes, Props and the Tasks popover show an `EmptyNote` naming what fills them; Messages and Values offer File → Open Sensor/Ephys Data…. No inspector page's minimum width exceeds the 280 px default, for every props kind; the minimum, not the preferred width, is what decides whether a page's scroll area shows its horizontal bar.

**Consequences.** Tests that click the flows' buttons are unchanged; the buttons are the same objects, some now reached through the overflow.

---

## 2026-10 · D-177 · Plot rows: the gutter names each trace; quiet row tools; lighter rules

**Context.** D-094 required that categorical colour never carry meaning alone and deferred the structural fix. Row close buttons were always drawn, rules and grid outweighed the traces in Light, and the default row height showed about two and a half rows at 1280×800 (INTERFACE_DESIGN_PLAN F-28, F-29).

**Decision.**
- **Redundant encoding is the direct label.** A plot row draws exactly one trace, and its gutter names it (with unit and range), so the trace is identified by its own label and position, never by hue alone. No dash cycle: a dashed pen costs pyqtgraph far more per segment than a solid one, against the 16 ms pan budget, and would add nothing a per-row label does not already say. A future surface that overlays several traces in one plot must label each trace directly.
- Each row's close tool is transparent until the pointer is over the row or the tool has keyboard focus (still focusable by Tab); the row's context menu gains Hide, the same command. Hover is computed on mouse movement only, never on the clock tick.
- Axis lines and tick marks are text colour moved 55 % toward the canvas; tick numbers and titles keep full text contrast; the grid alpha drops from 0.18 to 0.10, in both themes.
- Plot rows default to Compact, and a row added later takes the density currently chosen (it always took 110 px before).

**Consequences.** `test_bench_plot_pane.py` medians stayed within 5 % of the previous commit.

---

## 2026-10 · D-178 · No main toolbar; Align gets a one-click entry beside Open

**Context.** F-31: there is no `QToolBar`, and Phase 7 WP-10 promised Align a toolbar entry. DS-11 asked whether to ship a slim toolbar (Open…, Align, Add Prop, Command Palette, Fullscreen).

**Decision.** No main toolbar. Every candidate already has a one-click home after DS-3–DS-8: Open is the split button at the top of Sources, Fullscreen is a glyph under the videos, Add Prop is the Props page's Add, and the Command Palette has its shortcut and Help → Commands…. A toolbar row would cost about 36 px, and the window's minimum height on macOS is 469 px against the 640×480 floor. The one entry without a home, Align → Synchronize TTL / events…, becomes a glyph `ActionButton` on that action beside Open in the Sources page, where the recordings it aligns are listed.

**Alternatives.** A hidden-by-default toolbar would push the window over 480 px whenever it was shown; a status-bar Align button would sit away from the sources it acts on.

---

## 2026-10 · D-179 · Painted surfaces describe themselves on query

**Context.** Plot rows, Data Streams lanes, video panes and the 3D view are painted, so assistive technology found nameless rectangles (INTERFACE_DESIGN_PLAN F-32).

**Decision.** `ui/accessible_views.register_painted` records a role and describer functions per widget, and one `QAccessible.installFactory` factory returns a `QAccessibleWidget` subclass whose Value and Description call them when a client asks. Plots (Chart): each shown row's name, value at the playhead and unit, capped at 32 rows; lanes (Chart): the playhead, and each lane's span or event count; a camera (Graphic): time and frame, with the full readout as description; the 3D view (Graphic): point count and view angles. One interface per widget rather than per-row child interfaces: a Python-owned interface with no QObject behind it is deleted by Qt's accessibility cache, which is a crash waiting on a platform's timing. Nothing calls `QAccessible.updateAccessibility` on the clock tick. Every primary button takes Tab focus.

**Alternatives.** Rewriting `accessibleDescription` on every tick would push values per frame, against the 60 Hz budget.

---

## 2026-10 · D-180 · The inspector is a dock; the workspace column keeps its splitters

**Context.** The window was four nested splitters, so nothing could move to a second display except the plots' own Detach Plots (INTERFACE_DESIGN_PLAN F-34, carried from UX_FOUNDATIONS WP-11). The three inner splitters carry load-bearing contracts: proportional resize and minimum enforcement through `PaneProportions` (D-049, D-061, D-098), and the empty-window layout that holds plots and Data Streams at their minimum for the drop target (D-127).

**Decision.** The inspector becomes a `QDockWidget` (`inspector_dock`): left or right, floatable onto another display, closable, with its toggle under View → Inspector and View → Bring Panels Back re-docking it. Its arrangement is saved with `QMainWindow.saveState` under `window/dock_state`, and named workspaces store it as `dock_state`. A layout or workspace saved before this keeps its inspector width: the width is read from the old `splitter/horizontal` bytes and applied with `resizeDocks`, once, and the old key is removed. The workspace column — videos, 3D, plots, Data Streams, transport — stays the central widget with its three splitters, so `PaneProportions` and D-127 apply unchanged; the plots keep Detach Plots for a second display.

**Alternatives.** Docking every pane would replace the proportion and empty-layout contracts with `QMainWindow`'s dock layout, which has no notion of either, and nested bottom docks cannot hold the transport full width under the plots.

**Consequences.** `MainWindow._h_splitter` is gone; tests that pinned it assert the dock instead. The default dock width is the page rail plus the old 280 px, so a page keeps its full width (the first cut left Sources 190 px against its 200 px minimum). `PaneProportions.distribute` now honours each pane's maximum as well as its minimum: Data Streams, sized by its lanes (D-171), keeps exactly that height and the surplus goes to video and plots instead of a blank band. The content split is therefore sized by content, not by a remembered ratio; the hand-set-ratio guarantee is asserted on the video/plot handle. The 640×480 floor and the empty layout hold.

---

## 2026-10 · D-181 · Every way in is visible; minimal axis labels; one look for glyph buttons

**Context.** After DS-7 only Open Videos was visible; Sensor/Ephys Data sat behind a split button's arrow and Reset Session behind `⋯`, and the user found loading slower than with the old stacked buttons. Plot gutters stacked name, unit and fitted range although the ticks already state the range. Glyph buttons were a mix of `QToolButton`s, which macOS draws boxed and with a drop-down arrow when they carry a menu, and flat push buttons; the video tools mixed text and glyphs. The Props page carried the belt editor's height under the ladder editor as an empty list.

**Decision.**
- The Sources page opens with **Open Files**: Open Videos… (primary), Open Sensor/Ephys Data…, Open Session…, Synchronize TTL / events…, then, after a gap, Reset Session marked destructive. One full-width button each, each its menu's own QAction; stacked, so no label widens the page. This amends D-175's split button and session overflow and D-178's Align glyph.
- A plot gutter names the axis: channel, and unit in parentheses. The range line is gone (amends the PLOT_UX_PLAN three-line gutter).
- Glyph buttons are flat `QPushButton`s throughout. `MenuGlyphButton` keeps its menu to itself and pops it on click, so no platform arrow appears. Every video tool is a glyph, names in tooltips and accessible names. Nav rail buttons stay tool buttons, as a distinct navigation control.
- The Props editor pages are shown one at a time in a plain container, so the container is the page's height, and lists stop at four rows.

**Consequences.** Tests that pinned the split button, the session overflow, the three-line gutter and the text toolbar buttons assert the new policy.

---

## 2026-10 · D-182 · The workspace column scrolls when the window is shorter than it

**Context.** The window's minimum height is the sum of the workspace panes' floors. It fitted 640×480 at the default font, but needed 487 px at 16 pt and 545 px at 20 pt, and a minimum taller than the display leaves the window unresizable with its bottom out of reach. The panes were already near their floors.

**Decision.** The workspace column (notifications, videos and 3D, plots, Data Streams, transport) sits in a frameless scroll area. When the window is at least the column's minimum, the column fills the viewport exactly as before; below it, a vertical scrollbar appears. The window minimum therefore no longer depends on font size. The inspector dock is unaffected; its pages scroll on their own.

**Alternatives.** Lowering every pane's floor further would make panes unusable at small fonts to fit large ones; refusing to shrink is what this replaces.

---

## 2026-10 · D-183 · The overlay says what the picture is; properties always open; nothing clips

**Context.** A camera's resolution and bit depth were only in the collapsed card panel. The quality badge and the picture's Properties… opened an import-report dialog that listed no properties and returned silently when no report was recorded, so properties seemed lost. The full OSD block kept its natural width and ran off narrow panes.

**Decision.**
- The compact overlay is two lines: time and frame, then resolution and bit depth (`1440×1080 · 12-bit`). The full block adds a Picture line with the pixel format. Depth comes from the decoded frame (`SourceFormat.bits`) once one exists, before that from the pixel format (`video_timing.bit_depth_of`).
- The timecode label takes its natural width when the pane has room and wraps at its spaces when it does not, leaving the camera name its shortest form; the name elides first. Every word stays inside the pane.
- One properties dialog for badge, card and picture: the source's properties panel as text first (now with Bit depth), then the import report when there is one. It opens whether or not a report exists.

**Amends** D-174 ("compact is one line").

---

## 2026-10 · D-184 · Clock drift is milliseconds gained per hour, everywhere

**Context.** Drift was held, stored, fitted and shown in parts per million, a dimensionless scale that says nothing about time to someone aligning recordings, and the user asked for it to be removed in favour of time or sample units.

**Decision.** One unit end to end: `drift_ms_per_hour`, the milliseconds a source's clock gains on master time per hour of recording. `TimeMap` multiplies by `drift / 3,600,000` (seconds per second); the sync fit reports `(scale − 1) × 3,600,000`; sessions write `drift_ms_per_hour` and the schema becomes 12; the drift fields hold and show ms/h with two decimals and give the same drift in frames per hour in their tooltip when the rate is known; every message uses `core.drift.describe_drift` (`+54.0 ms/h`, `+3.6 s/h` past a second an hour). The plausibility limit is 720 ms/h. Files from before schema 12 stored the drift ×1e6 under the old key; `core/drift.drift_from_legacy_entry` converts it on read (× 3.6), the only place the old key appears, and it is never written again.

**Consequences.** Earlier entries in this log quote drifts in the old unit; multiply them by 3.6 for ms/h. Every time mapping is unchanged numerically; tests that encode a drift's physics were converted by the same factor, not loosened.

---

## 2026-10 · D-185 · Display precision follows what a reader can use

**Context.** Several readouts carried more digits than the quantity supports: frame rates at three decimals, master times on hover at microseconds, thresholds and event times at six decimals.

**Decision.** Frame and sample rates show one decimal, or two when tenths would hide the difference (29.97 against 30 is 3.6 s per hour), through `time_format.format_rate`: overlay, Video Properties, source cards. Times a person reads -- Data Streams hover, metadata start, stimulus-grid events and windows, nudge messages -- show milliseconds. Threshold fields take three decimals. Kept at full precision on purpose: offsets (the spin box rounds what it stores, D-173), alignment residuals, the copyable Values text summary, props coordinates and calibration factors, and the stimulus grid's custom speed (30/230 real-time slow motion needs it).

---

## 2026-10 · D-186 · Plot labels carry the unit the file declares

**Context.** Loaders declare each channel's unit (`ChannelInfo.unit`: µV or mV from Neo/Open Ephys, deg and rpm from the AOL encoder, px from 2D tracking), but only units typed into the import wizard reached the plots, so an encoder velocity row read "encoder_velocity" with no unit.

**Decision.** The importer records the declared units on `SourceInspection.channel_units` (omitting channels that declare none), which rides the cache manifest so a cache hit keeps them. `SourceInspection.units()` merges import-wizard units over the declared ones; the import controller scopes them per source and hands them to the plot gutter (`name` then `(unit)`, D-181) and the Values panel. A manifest written before this field exists is back-filled once on its next open: the worker asks the loader for its channel list only -- no samples are parsed -- and rewrites the manifest. A loader that cannot answer leaves the bare name.

**Consequences.** No cache version bump and no re-import; a unit appears the first time an existing recording is reopened.

---

## 2026-10 · D-187 · Units reach every row, in one spelling, and are never guessed

**Context.** On an Open Ephys recording only CH1 showed µV. The import's units arrive once, when it finishes, but plot rows are built in slices across later event-loop turns (D-060), and units were applied only to rows that already existed. Separately, `NeoLoader` defaulted a signal's unit to "uV" before reading neo's, and gave TTL event channels the pseudo-unit "TTL".

**Decision.** `PlotPane` keeps the units it is given, keyed per source, and applies them to each row as it is built. `NeoLoader` takes the unit only from neo's quantity (empty when it has none) and gives event lines no unit -- their name already says TTL. `core.source.display_unit` is the one normalising step every loader's declared unit passes through at import: "dimensionless" and similar read as no unit, and ASCII micro spellings (`uV`, `um`, `us`) read as `µV`, `µm`, `µs`. All electrophysiology still enters through `NeoLoader`; Open Ephys sessions hand each stream to it, and `open_ephys_format` reads only what neo does not expose.

---

## 2026-10 · D-188 · NWB files open as a session, read with h5py alone

**Context.** Neurodata Without Borders is the standard container for neurophysiology: one file per session holding electrophysiology, imaging, behaviour, trials and spike-sorted units, each with its own clock, all counting from one declared instant. Nothing here could open one. Three things about the application shaped the design: a source is identified by its path everywhere (sidebar, coverage, inspections, offsets, undo), a session scanner was only ever asked about folders, and the importer could read either one shared clock (`read_all_chunks`) or channels one at a time.

**Decision.**
- **Reader.** `loaders/nwb_format.py` (structure), `nwb_read.py` (samples), `nwb_types.py` (type ancestry) and `nwb_text.py`, on h5py, which is already a dependency. A `TimeSeries` is recognised by structure -- a `data` dataset plus `timestamps` or `starting_time` -- so extension types load; `neurodata_type`, resolved through the specification cached in the file, only refines how (`ElectricalSeries` columns are named by electrode id, `RoiResponseSeries` by ROI id, `SpatialSeries` by axis; anything inheriting `ImageSeries` is imaging). Values are `data × channel_conversion × conversion + offset` in the declared unit. NWB 1.x, Zarr-backed NWB and plain HDF5 are refused by name. Declined objects (`SpikeEventSeries`, `DecompositionSeries`, `ImageMaskSeries`, empty or 3-D non-image data) are listed with their reason.
- **Session from a file.** `NWBSessionSource` claims `.nwb` files, so the drop scan now offers *every* dropped path to session scanners, not only folders (`SessionSource.can_open` documents it; every existing scanner already returned 0.0 for files). Every item declares the file's `timestamps_reference_time` (else `session_start_time`) as its epoch, which also becomes the session zero: placement needs no fit. A start time without a zone is read as UTC and reported.
- **Time series: one source per file, one channel group per series.** `NWBLoader` exposes every series as channels named by where they sit (`ophys.DfOverF.RoiResponseSeries.roi12`; `.` nests in the channel tree and is safe in cache file names). It offers `iter_channel_groups()`, a third importer path beside `read_all_chunks` and per-channel reads: each group is one series on its own clock, read in one pass over its rows through the bulk builder, storing one timestamp array. A source's bounds are now the union of its groups.
- **Intervals and spikes.** `IntervalSeries` and `TimeIntervals` tables (trials, epochs) become 0/1 channels on a regular grid of at most 1 kHz and 4 M samples, where a sample reads 1 if any interval overlaps its cell -- edge samples alone draw a trial as a ramp or, past the 10×-median gap threshold, not at all. Units become pulse trains with exact spike times, the shape `NeoLoader` gives TTL lines. Trial rows and `AnnotationSeries` become messages.
- **Imaging: its own path inside the file.** Each imaging series is a `VideoSource`, `NWBImagingSource`, named `session.nwb/acquisition/TwoPhotonSeries` because the file's own path already names its time series and a shared path made the two one source (coverage, inspections and offset nudges all resolved to the video). `core.source.container_of` / `source_exists` make such a path count as present on restore and relink without naming any format: its nearest existing ancestor is a *file*. The frames are written once to a lossless FFV1 MP4 proxy in the cache, pixels as stored (`gray16le` for 16-bit, so display levels window the real range), with each frame's NWB timestamp as its presentation time -- MP4 because Matroska rounds to the millisecond, and a series starting before zero is written from its first frame and placed by a declared offset because MP4 drops negative presentation times. The proxy's entry is keyed on file *and* series so it never takes the time series' entry (HANDOUT trap 0g). Clip and stimulus-grid export now read the media a pane decodes (`VideoGrid.media_path_for`), not its name.
- **A removed plot row's button is deleted by Qt, on the GUI thread.** The 3.11 suite hung intermittently (3 runs in 8) in a test fixture: the main thread waited on a pyramid-save worker, and the worker was inside `~QToolButtonWrapper → ~QWidget → QWindow::close → flushWindowSystemEvents`, holding the GIL while waiting for the main thread. Python's cycle collector had picked that worker to free a removed row's close button, which `_RevealOnFocus` kept in a cycle with its `QGraphicsProxyWidget`; a proxied widget is a hidden top-level window, whose destructor waits on the GUI thread. The same could happen in the application on any importer or decode thread. Rows now leave through `plot_row.detach_row`, which `deleteLater`s the proxy, and the filter holds the proxy weakly so no cycle remains.
- **The video probe never leaves PyAV's log callback behind.** Found while chasing that hang, and fixed on its own merits: `video_standard._holds_video_stream` quietened FFmpeg with `av.logging.set_level(PANIC)` and restored what it saw, a process-wide swap; two overlapping probes each saved the other's PANIC, and the last restore left PyAV's Python callback installed, which takes the GIL and two Python locks from inside FFmpeg's threads. NWB paths made overlapping probes common. The probe now skips anything that is not a regular file and `.nwb`, leaves logging alone when PyAV is already silent (its default since 13), and serialises the swap when it is not.
- **Kind-aware resolution.** `LoaderRegistry.find_best_loader(path, kind=...)`: one `.nwb` is both a time-series and a video source, so video opening and restore ask for a `VideoSource`, data import for a `TimeSeriesSource`.

**Amends D-070.** NWB electrophysiology does not go through neo. neo's `NWBIO` imports pynwb, reads into neo objects eagerly, and reads only the ephys -- not imaging, behaviour, trials or units -- so it could serve one part of a file through a second reader while the rest went through this one. D-070's point stands for acquisition formats (Open Ephys, Neuralynx, SpikeGLX): one reader per *kind of file*, and NWB is one kind of file read by one reader.

**Alternatives rejected.** *pynwb*: its HDF5 layer is h5py, so it reads samples no faster; it refused a real DANDI file whose cached specification conflicted with pynwb 4 unless namespaces were not loaded (the feature it would have been here for); it builds the whole object tree before returning and adds pandas. *One source per series*: every series would need its own path. *Imaging under the file's own path*: measured in the running application -- one coverage lane and one inspection for two sources, and nudging the series' offset moved the imaging. *One imaging series per file*: multi-plane files hold several, and with a path each there is nothing to gain by hiding them; the review dialog is where an unwanted plane is skipped.

**Measured** (`tests/benchmarks/test_bench_nwb.py`, Apple Silicon): 32 ch × 30 kHz × 60 s gzip ephys imports in 3.8 s; 600 ROI channels × 50 000 samples in 2.2 s (13.5 s before `ChannelStage.materialize` wrote and returned one-chunk channels without a memory map: creating, flushing and re-mapping each fresh file cost ~17 ms per channel on macOS); a 512×512 16-bit proxy encodes at ~230 frames/s on incompressible data; scanning a file's structure 1.3 ms; a second open (import and proxy cached) 57 ms. Budgets are in BLUEPRINT.md.

**Superseded by D-189 for storage support and D-191 for the default imaging viewer.** ndx-pose as a pose schema, ragged trial columns as
message text, and external videos' per-frame timestamps remain outside this decision.

## 2026-10 · D-189 · NWB 1.x, Zarr and DANDI streams use the NWB chunk reader

**Decision.** D-070's only sample-reader exception remains NWB. A small storage adapter gives the
D-188 structural scanner and chunk reader local HDF5, NWB 1.x HDF5, Zarr v2/v3, and remote DANDI
HDF5/Zarr handles. NWB 1.x places series under `acquisition/timeseries`, may put version and epoch
in datasets, and may declare its type through `ancestry`; these are read explicitly. PyNWB-compatible
NWB 2 files keep the D-188 structure, scaling and timing semantics. The reader does not build an
eager PyNWB/neo object tree for every source, so a cached extension specification conflict does not
refuse the rest of a session.

**Streaming.** File → Open NWB from DANDI accepts a DANDI asset download URL or its public S3
content URL. A small `.nwb-link` containing that address lives under the per-user application-data
folder, outside the derived-data cache, so saved sessions can reopen it. `fsspec` reads HDF5 by
HTTP ranges and Zarr by metadata and requested chunks over HTTPS. Older hdmf-zarr v2 stores with a
numeric fill value for object arrays are corrected in memory at the Zarr store boundary only.
External videos named by a streamed NWB remain local-file references and are reported as such.

**Dependencies.** `zarr` (MIT), `fsspec` (BSD-3-Clause), and `aiohttp` (MIT AND Apache-2.0)
are pip-installable on Windows, macOS and Linux and compatible with AGPL-3.0-or-later.
Each is needed for lazy local Zarr or remote range/chunk reads; none requires an OS package. Proxy
encoding remains one atomic operation: cancellation is available before encoding and disabled
while the copy is being written, while its percentage appears in the status area and Tasks panel.

---

## 2026-10 · D-190 · Two-photon stacks are imaging sources with their own viewer

**Context.** A two-photon acquisition is a time-indexed array, not a camera container. Feeding
HDF5 or TIFF stacks through PyAV would lose dataset axes, channels and acquisition timing, and
eagerly loading a stack would exceed the idle-RAM budget. Users need to adjust brightness and
contrast, smooth noisy frames, and overlay channels -- and none of that may move a frame in time.

**Decision.** `ImagingSource` is a third file-source plugin contract alongside the frozen
`TimeSeriesSource` and `VideoSource`: `open(path, config) -> ImagingMetadata` (frame times,
shape, dtype, channel count) and `read_frame(index, channel=0)` returning one 2D plane. The
HDF5 reader reads one hyperslab, the TIFF reader one page (plain, OME, and ScanImage's
channel-interleaved pages with its scan rate as timing). Channels are a view choice; a dataset,
axis order, depth plane or missing frame rate is an import choice, raised as
`ImagingChoiceRequired`, asked once, and saved in the session -- never guessed. A typed frame
rate beats the file's.

The viewer sits in the lower half of a vertical split beneath the 3D pane and picks the frame
whose presentation interval contains master `t`, like video. One reader thread per shown stack
coalesces requests, caches raw planes under a 128 MiB byte budget (strided to ≤ 1024 px), and
renders there, not on the UI thread (the D-093 rule for video): each channel has a measured
reference window (0.5/99.5 percentiles) plus brightness (moves the centre by up to one
reference width) and contrast (scales the width by up to 16× either way); the moving average
is **centred and odd-length (1–31)**, truncated at the stack ends, so averaging never shifts an
event in time; visible channels add in named colours (defaults green/magenta/cyan/yellow,
CVD-checked, colour named beside each swatch). Display edits are undoable
`SetImagingViewCommand`s that merge per stack and control; a measured reference window is
stored with the view so a reopened session draws the same picture. `.avv` schema 13 records
loader, import choices, time mapping (ms/h, D-184) and display view per stack. File → Open 2P
Imaging… has a button on the Sources page (D-181).

**Dependencies.** Existing `h5py` and new `tifffile` are BSD-3-Clause and compatible with
AGPL-3.0-or-later. `tifffile` is pure Python and pip-installable on Windows, macOS, and Linux.
`napari`, `Dask`, and `imagecodecs` are not runtime dependencies; a page needing an absent
codec is reported for that page. PyAV remains the decoder for videos. The PyInstaller bundle
collects the installed `h5py` and `tifffile` licence notices under `licenses/`.

---

## 2026-10 · D-191 · NWB image series use the two-photon viewer by default

**Decision.** An NWB session offers each embedded `ImageSeries` as an `ImagingSource` in the
two-photon viewer. `NWBStackSource` opens the selected HDF5, Zarr or DANDI container and slices
one stored image plane per frame request. NWB timestamps remain the source frame times, so the
series keeps its position against the file's time series on the master clock. A named series path
is still the source identity for undo, coverage, save and relink. The existing `NWBImagingSource`
video proxy remains available for video-compatible consumers; encoding it reports progress and
finishes an in-progress copy before publishing its cache entry.

---

## 2026-10 · D-192 · The imaging viewer counts its average either side, zooms like the video, and reads NWB depth as depth

**Decision.** *Average* is entered as a half-width -- Off, ±1 … ±15 frames -- and stored, as
before, as the odd frame count (`ImagingView.average`, schema unchanged). A frame count accepted
values it could not show: the centred window has no even length, so a typed 2 was silently
rounded back to 1. The imaging picture, the video panes and the 3D view carry the same
`ui/zoom_controls.ZoomControls` strip in their bottom-left corner, each driving its own view's
zoom (wheel zoom about the cursor, middle-drag pan, double-click to fit, as on video); the 3D
orientation triad moves up to clear it. Reset in 3D restores zoom and pan, not the orbit. The
imaging controls sit below the picture, Average shares the slider headings' row and Auto levels
the frame status line, so the picture takes the height. `NWBStackSource` treats a third frame
axis on a `TwoPhotonSeries`/`OnePhotonSeries` as depth planes and asks for `z`, as the HDF5 loader
does; NWB keeps optical channels in separate series, so overlaying planes as colours was wrong.

**Alternatives rejected.** *Rounding even counts up* still shows a value other than the one typed.
*A shared zoom across panes*: the panes show different things at different scales. *Treating any
third axis as channels*: true only of plain `ImageSeries` colour images, which keep that reading.

---

## 2026-10 · D-193 · NWB ROIs are shown together as a grid, and plot rows paint once per load

**Decision.** `loaders/nwb_roi_grid.NWBRoiGridSource` is an `ImagingSource` that tiles every ROI
of a `PlaneSegmentation` into one picture per frame, in reading order on a near-square grid with
one-pixel NaN gutters. Each tile is the strongest evidence the file holds: raw pixels in the box
around the ROI when an image series on the same imaging plane covers every mask, otherwise the
mask with its pixels set to the ROI's value in that frame of the `RoiResponseSeries` (DfOverF
before Fluorescence), labelled as such. Pixels outside a mask are NaN, so the levels are
measured on cells. A tile is sized to the ROI's nonzero-weight pixels: some writers list a cell's
whole scan patch with zero weights outside the cell, and boxing those left each cell a speck. The NWB session offers each such grid as an item next to the image series;
its path is the segmentation's object path, and `can_open` claims only paths through
`ImageSegmentation`. Masks are read once at open; a frame is one response row or one raw plane
(about 0.6 ms for 231 ROIs).

While queued plot rows are being built (D-060), the plot view has updates disabled and paints
once in `_finish_loading`. Each slice used to repaint and re-lay-out every row built so far,
which is quadratic: a 234-row NWB import blocked the UI thread for about 11 s, and the slicing
did not help because the paint, not the construction, was the cost.

**Alternatives rejected.** *Tiling separate image series*: patch-scanned files may store only one,
which leaves nothing to tile. *Making up per-cell movies from the trace and the mask*: that would
look like imaging; the trace on the mask is labelled as a map of the trace. *Building plot rows
in larger slices*: the paint cost still grows with every row.

---

## 2026-10 · D-194 · An imaging stack opens with a default reading; the pane corrects it

**Amends D-190.** A stack no longer asks for its axis order or depth plane before it opens. The
loaders use the configured order, else the file's tag when it forms a valid order (T present,
YX last, leading axes from T/C/Z), else `core/imaging_axes.default_axes`: the largest leading
dimension is time, one of at most four is channels, the rest depth. The first depth plane is shown
until another is picked. `ImagingMetadata` carries the stored `shape`, the `axes` used and
`depth_planes`, and the imaging pane offers every other valid order in an **Axes** list named by
meaning and size ("Time 2000 · Channels 2") and a **Plane** box, shown only when there is a choice.
A pick is a `SetImagingLayoutCommand` that reopens the stack with the new `axes`/`z` import choices
(kept in the session), its time mapping intact and its levels re-measured; undo reopens it as
before. The reopen is not a new source and records no `AddSourceCommand`.

Users who could not say what "TCYX" meant were stuck at the question with no data on screen; the
data itself is the best help in choosing. A wrong default is visible at once (frames that are
channels flicker, a channel axis shows a few frames), unlike a wrong frame rate, which is still
asked: it shifts every event with nothing looking wrong. ImageJ's `fps` tag is not read as the
acquisition rate; it is the playback speed the file was saved with.

---

## 2026-10 · D-195 · Acquired channels are named and chosen apart from their display colour

**Decision.** The imaging controls are a headed grid -- Channel, Colour, Brightness, Contrast --
with one tick box per *acquired* channel, labelled with the name the file gives it
(`ImagingMetadata.channel_names`: OME `Channel@Name`, an HDF5 `channel_names` attribute, NWB
series names or the plane's single `OpticalChannel`; `Ch N` otherwise). The tick box is shown even
for one channel. The colour list beside it is only the display colour. With one channel the box used
to be hidden and the row read "Image [Grey]", so the only control in sight was the colour, and it
was taken for the channel selector.

`NWBStackSource` reads series that share an imaging plane (compared as objects), a frame shape,
a length and identical frame times as the channels of one stack; the NWB session offers each such
group as one item whose path is its first series, with the others in the `channels` import choice.
NWB stores each optical channel as its own series, so without this a green and a red recording
could only be viewed one at a time. Merged channels are named by what distinguishes their series
(`TwoPhotonSeriesGreen`/`Red` -> `Green`/`Red`).

**Kept.** Default colours stay green/magenta (D-190) even for channels named Red: red/green is the
pair colour-vision deficiencies lose.

---

## 2026-10 · D-196 · Imaging is a source like any other; one vocabulary per concept

**Context.** The imaging and NWB work (D-188 – D-195) postdated Phase 9 and did not adopt its
patterns: stacks had no Sources card, so no Properties, Copy details or overflow Remove, and their
offset and drift were edited on the pane, a second home beside the cards' spin boxes (D-175). Data
Streams labelled them "Data"; the pane counted frames from one and printed raw seconds where the
video overlay counts from zero (the integer an exported row carries) and shows `HH:MM:SS.mmm`;
video and imaging levels offered different buttons; "Open Video(s)" survived as a dialog title;
DANDI had no Sources button; and the translation gate did not read notifications, standard
dialogs or f-strings.

**Decision.**
- Each stack has an `ImagingInfoWidget` card in an Imaging group on the Sources page (hidden when
  empty), with the camera card's header, overflow and Timing disclosure. The pane keeps the stack
  choice, the picture and its display controls. Data Streams labels the lane Imaging.
- The pane's readout is the video overlay's: `format_clock` time, zero-based `f i / n-1`, then
  `describe_picture` (`512×512 · 16-bit`). Export Snapshot includes the imaging picture.
- Both levels panels offer **Auto** and **Full range**. Their slider models stay: Black/White/Gamma
  on 8–16-bit video, Brightness/Contrast on imaging, both standard (ImageJ shows both) and both
  stored in session files.
- "Open 2P Imaging…" is **Open Imaging…** (id pinned as `file_open_2p_imaging`); loader names say
  the kind of data with the format in brackets, not the rig. Open dialogs take their title from
  their action and accept several files, and none filters by extension, since a plugin may claim
  any (rule 5). Open NWB from DANDI… becomes **Open NWB…** (id pinned as `file_open_nwb_from_dandi`), taking a local file or folder or a DANDI asset URL in one field, with a Sources button (D-181).
- A malformed axis order is reported, not asked for as letters (D-194); the unreachable plane
  prompt is gone.
- `i18n.untranslated_calls` also reads `notifications.show_*`, `QInputDialog`/`QFileDialog`
  titles and prompts, and f-strings in every scanned position.
- Margins and gaps use `design_tokens.spacing` throughout `ui/`; off-scale values rounded down so
  no minimum grows. The saved-layout commands moved from `MainWindow` to `ui/workspaces.py`.

**Not done.** The imaging pane has no Fullscreen of its own; only video panes do. `main_window.py`
remains far above D-148's 1 000-line target.

---

## 2026-10 · D-197 · One publication path for authored files and exports

**Decision.** `core/artifacts.py` names every authored file and requested export by stable ID,
destination class, schema, provenance carrier, overwrite policy and read-back status. Cache entries
stay outside this registry: they are disposable and `cache_store` remains their deletion authority
(D-160). `core/artifact_io.py` stages a unique sibling, syncs it and its containing folder where
supported, and publishes it atomically. It protects every loaded source and the cache root, and
rejects names Windows cannot represent. Failure or cancellation removes only its own stage. A
locked destination is an `ExportError` with the recovery of closing it in the other program and
retrying.

Authored sidecars are queued as plain-data jobs through `MainWindow._run_job`; while one path is
being written, later revisions of that path coalesce to the newest. Export files use the same
publication boundary. The Exports inspector is the visible home for requested outputs; File menu
actions remain live `QAction`s and supply their labels and enablement (D-092). This amends D-100's
choice to keep recording exports outside its dialog: that dialog continues to group a person's
changes, while the inspector provides the shared entry point.

Where an external format has no extensible metadata field, a sibling `<name>_avialsync.json`
records provenance. CSV remains UTF-8 without a BOM, because the strict DeepLabCut header and
non-Excel parsers depend on its first cell. BIDS physio is outside this decision. A retraining CSV
remains DeepLabCut's three-row layout; a lab can use DeepLabCut's `convertcsv2h5` to produce
`CollectedData_<scorer>.h5`, avoiding a new pandas/PyTables runtime dependency. The app does not
claim the CSV alone is a complete HDF5 training package.

Custom-marker sidecars retain the existing DeepLabCut stem-based filenames
(`FaceCam_eks.csv` → `FaceCam_eks_custom_markers.csv`) so saved sessions and
anipose scans keep finding them. Their naming rule is explicit in the registry;
other source-derived sidecars use D-160's full-name encoding.

**Consequences.** A writer that needs a new format gets one registry entry and uses `publish` or
`publish_dir`. Format metadata records `avialsync <version>`, schema, UTC write time, source names
and sizes, session and accepted TimeMap when supplied, and edit counts. The publication boundary
protects source files even when a caller's save dialog gives back a loaded source's path.

Export prompts follow D-196: a save or folder prompt takes its title from its File action, and
`i18n.untranslated_calls` reads the titles passed to `choose_file` and `choose_folder`. The Exports
page has no heading of its own, since its tab names it, and uses its sibling pages' margins. A
folder prompt opens in that kind's last folder.

## 2026-10 · D-198 · Retraining exports are copyable, complete project-root trees

**Decision.** Export Changes offers a new bundle folder for each corrected pose source. Its
contents, rather than the folder itself, are copied into an existing pose-training project root;
the export never asks for or writes into that project. The user enters the project's scorer name.
The DeepLabCut profile writes `labeled-data/<video>/CollectedData_<scorer>.csv` and its PNGs;
multi-animal sources retain the `individuals` header. The Lightning Pose profile writes a
single-view `CollectedData.csv` at the bundle root and its PNGs under `labeled-data/<video>/`.
Lightning Pose multiview is not represented by independently exported view files: its rows must be
matched across cameras using accepted timing evidence before such a profile can be offered.

The worker publishes the bundle as one directory only after every requested frame decodes, every
PNG saves, and all written coordinates are finite and inside the image. A failure or cancellation
leaves no partial training set; an existing bundle is left alone. High-bit-depth greyscale frames
use the same worker-side display window as the video pane. The provenance companion lists the
exported frame indices, body parts, and label counts so the contents can be reviewed.

**Retained choices.** Unedited model predictions on corrected frames remain labels (D-100), as
requested for the current training workflow. DeepLabCut H5 conversion stays in the target project,
per D-197; AvialSync does not add pandas/PyTables to its runtime. The scorer placeholder is blank
until the user enters a name, so a hard-coded scorer cannot silently miss the target project.

## 2026-10 · D-199 · Reused cache and exported data follow the displayed source and clock

**Decision.** A worker reference snapshots the array directory actually displayed, including an
edited tracker generation, and a copy of the complete `TimeMap`, including exact frame-index
evidence. It pins that directory while the reference lives. Data slice, A/B statistics and
stimulus-grid workers use these snapshots. CSV writes float64 timestamps and values with
round-trip text precision; CSV and Parquet iterate bounded chunks. Parquet names its mask
`gap_after`, matching the stored fact that a timestamp gap follows that sample. Time-series
readouts, wheel motion and pose overlays use the last available sample at or before the cursor,
rejecting times outside coverage and in measured gaps. The 3D viewer refuses XYZ axes with
differing timestamp grids instead of combining equal-length arrays from different clocks. For
more than 100,000 samples, distinct timestamp files are treated as unmatched even when they may
contain equal data; the view reports that it hid those points. Coarse plot queries reduce
partial edge buckets from only in-window raw samples; interior bucket timestamps remain an overview
approximation, so zooming to raw samples is required to date an extremum exactly.

**Cache.** The derived cache survives normal session close. Invalidation keys now use nanosecond
mtime and first/middle/last content samples, or a recursively named and sampled file tree for
directory sources. An Open Ephys stream also depends on the recording root's `structure.oebin`.
The warm importer checks the manifest's array sizes and the base arrays' shape and dtypes before
reuse. The video loader obtains frame times through the playback decoder's one versioned
PTS/keyframe index, validated against the source key, stream time base, monotonic order, and
saved table checksums. No second frame-time array is stored. These sampled hashes reduce stale
reuse risk
without the open-time cost of hashing every byte of large recordings; a write confined to an
unsampled region while size and mtime are both restored remains a limitation.

**Storage and retention.** Time columns remain float64. A value column uses float32 only when
each imported chunk survives a float64→float32→float64 round trip; otherwise it stays float64.
The stage writes a valid `.npy` payload from the start and finalizes its fixed-width header before
renaming, avoiding a second raw write for float64 arrays. File → Cache → Trim Cache is a manual
cleanup of owned, unpinned entries unused for 30 days or beyond a 10 GB soft limit; an active
entry can keep total usage above that limit. Trimming protects loaded sources without closing or
reimporting the session. Cache versions were bumped so older imported arrays and video indexes
rebuild on first reuse. This amends D-008's edge-only hash and D-023's
conditional float32 implementation without changing the user's files or D-160's cache location.

## 2026-10 · D-200 · Bounded previews and pinned, validated derived generations

**Decision.** The import wizard receives a 64 KiB prefix read by a registered worker; constructing
the dialog does not read the source. Stimulus-grid overviews query their pyramid on a registered
worker. Retraining exports capture reader references and edits on the UI thread, then assemble
whole corrected frames on the export worker. Corrected pose copies convert sample edits and identity
routes to video frame numbers there as well, using a pinned source clock. The plotted accessible
value and stimulus markers use the same gap-aware available-sample rule as other readouts (D-199).
The launch-time recovery snapshot and dismissal marker are also read through a registered worker;
its result is ignored after a save, reset, or restore invalidates that offer.
`TimeMap.copy()` shares its already-copied, read-only exact-evidence arrays; changing either map
replaces its array references, so an export snapshot keeps its original evidence without copying
millions of pairs on the UI thread.

A reader pin and cache replacement or eviction share one process-local lock. A pinned base entry
or edited generation cannot be renamed, deleted, or replaced; a replacement requested during a
running reader reports that the entry is in use and can be retried. The staging directory is
removed on failed import. This also applies to direct cache removal, not only budget trimming.
The lock reserves the entry briefly and is released during the slow file swap or tree removal, so
starting a UI export never waits for that disk operation. The reservation coordinates work in one
application process; another process can still modify the cache.

Every imported array has a size and sampled first/middle/last fingerprint in the manifest. Warm
reuse checks these and the dtype, length, and shape of every stored pyramid level on the import
worker. The cache version increments so older manifests rebuild. As with the source key, an edit
confined to unsampled content with preserved metadata remains undetectable without a full scan.
Separate channels with identical float64 timestamp sequences share a read-only cache file after a
streamed content digest confirms equality, so 3D XYZ grids longer than 100,000 samples can be
recognized without scanning them on the UI thread. The importer copies when hard links are not
available.

The 3D pane prepares XYZ arrays, bounded trajectory samples, and skeleton estimates for all six
vertical-axis choices in a registered worker. The old pose clears when a new selection starts;
the UI installs only the newest result and can
change vertical axis without rerunning geometry inference there. This keeps cold mmap reads and
derived geometry off the event loop while retaining the same per-source inference rule.

## 2026-10 · D-201 · Sync confidence requires shared evidence and bounded presentation work

**Context.** Equal-rate independent videos can have identical presentation timestamps; a fit can
also pair events within a broad search window while leaving precision between events unknown.
Missing TTL samples and an already-mapped reference clock add further ways to misstate confidence.
Separately, plot pages, evidence plots, and million-frame exact mappings did data-sized work on the
UI thread.

**Decision.** Local video PTS are target time axes only, and a video is refused as a reference in
every fitting mode. Exact index mapping requires a recorded exposure strobe declared for that
camera, complete pulses, no index offset, matching frame count, and agreeing interval patterns;
when those hold, `auto` returns it before the affine search. Every reference carries its clock's
accepted TimeMap and is fitted in master time; each match keeps its raw time and the proposal its
clock identity. Missing samples, non-finite values, and the recording start are unknown, never low:
pulses with an edge there are excluded, counted, and refuse exact indices. The pair-search
tolerance is separate from the required precision. Precision is verified only when the worst
residual and the plausible free-clock wander (`MAX_PLAUSIBLE_DRIFT_MS_PER_HOUR`) over the largest
unsupported interval and over the target-side extrapolation all fit the requirement; piecewise fits
use leave-one-out knot error as their residual. Unverified fits remain applicable and say so; a
requirement of zero means "not assessed", for records older than this. Videos, sensors, and
trigger files are placed through one install path for accept, undo, and redo. Plot pages and
evidence summaries are prepared on registered workers and installed whole only when current; plot
page jobs announce themselves only past 0.5 s. The page worker reads each row's own pyramid reader
with a frozen copy of its TimeMap; `PyramidReader` locks its level cache. Exact arrays are
validated once and frozen on a worker, then installed by identity (`PreparedExactMapping.adopt`)
everywhere after, including a reopened session, and interpolated by binary search.

**Alternatives.** Equal frame rates and count agreement alone cannot show a shared start or rule
out a drop plus an extra event. Tightening the search tolerance to the precision requirement would
discard useful matches without testing long unsupported spans. Judging extrapolation on the
reference side marked a fully covered video unverified when the DAQ ran longer, and passed a
sensor whose recording outran its pulses. Revalidating and copying exact arrays on every
acceptance or undo would stall the UI and double memory use, and `np.interp` copies read-only
arrays on every call (16 MB per lookup at a million frames). Opening a fresh reader per row per
page made a warm 48-row page seven times dearer and held extra memory maps. Announcing every page
job replaced whatever the status line said on each page flip.

**Addendum (span change, sensor targets).** A 48-row span change held the UI for 70–140 ms
before any data was read: pyqtgraph applied each linked view's transform at paint time and so
painted twice, every row rebuilt a three-level X grid (80 % of its lines at the finest level),
48 hidden top axes re-rendered an HTML label, and Qt bounded every row's lines although the
stack, one tall view inside a scroll area, showed about ten. Transforms are now applied before
the paint, rows draw two grid levels, hidden axes keep no SI prefix, and rows beyond half a
viewport hide their data items (never their layout or the user's visibility), which a snapshot
lifts. The same change now holds the UI 49–57 ms; what remains is pyqtgraph's link
propagation and one paint, each under the 30 ms callback ceiling. A sensor target is thresholded
at its own midpoint, from its coarsest pyramid level, unless a threshold is typed: a fixed 0.5
found no pulses on a line that never reached it. A preview is discarded when its evidence
changes, and acceptance places the target the proposal was fitted for.

## 2026-10 · D-202 · AOL camera timing and microscope trial presentation

**Decision.** AOL camera rates are unknown unless the session declares one. A usable
`*-relative times.txt` file supplies frame times for MP4 and AVI alike, matched by the exact
camera stem; MP4 wins when both extensions share a stem. No undeclared 30 fps fallback is
allowed. The camera timing report is read for counts and rates, compared with timing rows and
video headers, and disagreements are source warnings. The median camera first-frame stamp is
the shared session start under the external-trigger assumption, while each camera retains its
own relative frame intervals. Wall-clock stamps remain local fields interpreted through the
existing session wall-clock convention.

One `HH-MM-SS` microscope folder is one session. The reader opens only ribbon scan volumes,
the readable timing fields in `params.mat`, and optional hybrid-mosaic ROI analysis. Raw ribbon
volumes form an in-memory, gutterless mosaic (oriented per D-203); mosaic frame time is the mean line
time. Cell masks and trace channels use the hybrid analysis, and mask crop geometry and grid
packing share the NWB ROI helper. Green defaults to h5py channel index 1 and red to index 0;
trial correction metadata takes precedence. `encoder_angle` stays loaded but hidden by default
because wheel props consume it. Session schema v14 stores channel visibility overrides.

The trial finder searches the camera-stamped day, derives a shared controller time-zone offset
from folder time and UTC `STARTTIME`, and offers only a unique containing or nearby trial. A
user-visible evidence notification precedes acceptance. Acceptance places loaded trial sources
at camera frame zero in one undoable grouped mapping and leaves the camera session's origin
unchanged. This assumes the camera and controller PCs use the same local zone and that camera
stamps represent the shared trigger start. Pairing has synthetic coverage but remains unverified
against a real same-session pair; the implementation does not use or modify the microscope
controller repository.

**Consequences.** A camera stop need not align across cameras because it is not externally
triggered. The reported exposure interval within a tiled frame may be about ±27 ms because the
displayed timestamp is its line-scan midpoint. The derived time-zone offset and trigger-start
placement must be shown to and accepted by the user; they are never applied silently. The
controller's optional clock-calibration correction remains out of scope.

---

## 2026-10 · D-203 · AOL microscope files open like any imaging stack, as the lab sees them

**Decision.** The AOL ribbon-scan and cell-ROI grid sources are registered built-in loaders
("Imaging Stack (MATLAB)", "ROI Grid (MATLAB)", "ROI Traces (MATLAB)"), named for the kind and
format like their HDF5, TIFF and NWB counterparts. A single `RibbonScan_ROI_*.mat` opens on its
own as stored: `uint16`, both channels, no NaN conversion, timed by that ROI's own line-clock
times when its trial's `params.mat` is beside it (a mosaic can carry only the frame midpoint),
else by a frame rate the user enters, as for any stack without timing. A dropped
`hybrid_mosaic_*_activity.mat` opens as its cell ROI grid.

Every plane, the lab's `source_roi_map` and the cell masks are transposed from h5py order back to
MATLAB order, so a ribbon tile is 51 rows by 15 columns and the mosaic matches the lab's own
figures (tiles across, then down; empty tiles bottom right). The trial's timing fields are read
directly or through a one-element MATLAB cell; the lab's green channel is read from a
`correction_info` group or from a cell of per-ROI structs, and used only when all agree.

**Why.** Real trials had no clock (cells were read as numbers), the imaging rows defaulted to
Skip in the import review because the sources were unregistered, and the view was the lab's
image transposed. ROI masks keep the shapes the lab's analysis drew (discs in this data); the
viewer neither redraws nor reshapes them.

---

## 2026-10 · D-204 · AOL experiments play end to end; the tree and its dendrite ROIs are rebuilt

> The joining clock is superseded by D-205: trials now play back to back, and cameras join too.

**Decision.** Dropping an experiment folder joins its trials into one session: one ribbon source
and one dendrite-ROI source span every trial that shares the first trial's scan, each trial at
its own `STARTTIME`, with one blank frame marking each gap. Trials are read lazily (three kept,
about 54 MB each). A trial scanned differently is reported and not joined. Analysed trials add
their cell ROIs and traces at their own start. A single trial folder still opens on its own.

The default mosaic is the dendritic tree as the controller reconstructs it, implemented from
the data rather than from its code: branch lengths come from `thin_mask.mat`'s
`branch_projection`, segments are numbered branch by branch, each branch is a column of its
stacked segments, and population patches (from the analysis's `first_population_roi`) pack into
a near-square block after the tree. Without branch data the lab's analysis map is used, then a
square grid. The dendrite ROI view keeps only the pixels inside `thin_mask.mat`'s masks and soma
masks: these are the lab's real ROI shapes. Cell-ROI crops always use the analysis map.

Frame rate, best evidence first: line clock, recorded duration, line-clock span, the controller
log's `@N Hz` for that trial, and only then a rate the user types; nothing plays at a guessed
speed. Channels whose acquired name is a colour start in that colour (Green green, Red red);
other channels keep the positional default, and the colour remains the user's to change.

**Why not join gap-free, or join camera files?** The camera record gate stays high across an
experiment, so the camera records through the gaps; removing them from the imaging would drift
it against the video. Per-trial camera files would need a multi-file video reader through
decode, proxies and export; none of the recordings here needs it, so it is not built.
Pairing a trial with a joined experiment loaded moves the whole experiment by that trial's
`STARTTIME` gap.

---

## 2026-10 · D-205 · AOL trials join back to back, cameras included

> Finding a trial's cameras by its name is superseded by D-208: they are matched by clock.
> Playing trials back to back is superseded by D-217: each trial sits at its `STARTTIME`.

**Decision.** An experiment's trials play back to back, as the controller's own analysis joins
them, not on their wall-clock `STARTTIME`: trial *k* starts where trial *k-1* ends, taking its
recorded length or its last frame plus one frame period if that is later
(`aol_microscope_trial.joined_starts`). Imaging, analysed trials' cell items and cameras all sit
on that one timeline, and pairing a camera session with a joined experiment moves it by the
matched trial's joined start (stored in the item's config, so placing it reads no file on the
UI thread).

Each camera's per-trial recordings join into one video. The camera PC names its folders after
the controller's trials, so a trial's cameras are found by that name: in the trial folder, or
under the **AOL camera saved-data folder** setting, mirroring `<date>/<experiment>/<trial>`.
Every segment starts on its trial's trigger and is trimmed to the trial's length (the camera's
stop is untriggered). The join is a stream copy into the per-user cache with a nanosecond
timestamp sidecar, keyed on every segment's size and mtime, and only intra-frame or
reorder-free video is joined; anything else is refused with a reason. The joined video's rate
is the camera's recorded one, not the container's millisecond time base. One trial's cameras
load directly, frame 0 on that trial's `STARTTIME`.

Nothing about the scan is fixed in code: tile sizes, ROI counts, branch lengths, channel
counts, trial lengths and camera rates come from the files. The 5 ns line tick is the
controller's documented clock and is checked against every trial's recorded duration; beyond
1 % the tick is taken from the recording and the timing note says so. The tile skew in the
timing note is measured per trial. Frame stepping (Left/Right, comma/period) steps imaging
frames when no video is loaded.

**Why back to back.** The cameras are segmented by the controller's trials, so there is no
footage in the gaps for joined imaging to drift against, and back to back is how the lab's own
figures and analysis present an experiment. The wall-clock gaps remain in each trial's
`STARTTIME`, which pairing still uses as evidence.

---

## 2026-10 · D-206 · Offer only the choices a source can use

**Decision.** The import review offers, for an item a session named, only *Skip* and that
item's own loader (with its kind aliases): the session already knows what the file is, and a
list of every installed format only invites misreading it. Loose files still list every
loader. The *Use as* and *Calibration (XCP)* columns appear only while some row has a pose role
or a Vicon calibration to choose, and are re-checked when a type changes. Each name in the list
is drawn once (the table item keeps it for readers, transparent; it used to be painted under
its label and read as smeared bold).

A stack whose loader fixes its axis order -- every AOL source -- declares no reinterpretable
order, so the imaging viewer hides its *Axes* row (D-194 remains for generic HDF5/TIFF stacks).
Imaging sources, their cards and sensor cards are named by the session's label when it gave
one ("experiment_2 — 16 trials — dendrite ROIs") rather than by a file name (`thin_mask.mat`).

Picking a stack in that selector while the playhead is outside it moves the playhead to the
stack's first frame: the pick is a request to see it, and a ten-second analysis inside a joined
experiment otherwise looked like the selector had done nothing.

---

## 2026-10 · D-207 · AOL is the tiled ribbon scan, its trials and its cameras; data alone navigates like video

**Decision.** An AOL trial or experiment loads one imaging source -- the tiled ribbon scan as the
reconstructed tree -- plus its cameras. The dendrite-ROI view, the lab's cell-ROI grid and its
traces (D-203, D-204) are removed: the tiled scan carries the data, and the analysis views were
read as duplicates and as unexplained circles. The trials are declared as
`SessionLayout.segments` (Unix-epoch `(start, end, name)`), drawn as a Trials lane in Data
Streams and as dashed boundaries on every plot row; a later file drop does not clear them, a
session reset does.

Every navigation control works with no video loaded: Left/Right step the shown imaging stack's
frames, or else the first visible plot row's samples (`PyramidReader.neighbour_time`); a click
inside the Data Streams page window seeks where it landed, and only a press that travels the
platform drag distance moves the page. Clicking a plot, the slider, Shift+arrows, Space, Home
and End were verified on imaging-only and data-only sessions.

---

## 2026-10 · D-208 · AOL cameras are matched to trials by when they recorded; drops pair across folders

> Supersedes D-205's "a trial's cameras are found by that name".

**Decision.** The camera PC names a recording's folder by its own clock when it arms, seconds
before the controller names the trial, so names never agree. A camera recording is paired with
a trial by, in order: being saved in the trial folder; carrying the trial's name; its first-frame
stamp falling within the match tolerance of the trial's `STARTTIME` on the session's camera
clock; or being the only recording left between two pairs, beside the only trial left there
("order only", reported). The camera clock is the controller's zone (from its folder names) plus
the skew most recordings agree on to within 1 s, so one early camera cannot move the others.
Pairs are one to one and keep both sides in time order. A single trial is matched against its
whole experiment, because a lone pair always agrees with itself.

A recording within 1 s of its trial's trigger starts on it (stamp jitter measured on real data:
0.28 s). Beyond that it is placed where its own clock puts it, keeps only its frames inside the
trial when joined, and is reported; one entirely outside its trial is reported and not joined,
as is a recording no trial was running for. Recordings are looked for in and beside the trial
folders, under the camera data folder setting, and in any sibling of the date folder that
mirrors `<date>/<experiment>`.

`SessionSource.scan_together(paths, loaded, registry)` is an optional hook asked once per drop:
it may claim several dropped paths as one session, and sees the sources already open at their
current epochs. AOL uses it so that several trial folders join back to back, trials and camera
folders dropped together pair with each other wherever the cameras are, cameras dropped onto
open trials join them where they sit (hand corrections included), and trials dropped onto an
open camera session are shifted onto its cameras. Several camera recordings dropped with nothing
open are one experiment's cameras, never a session each: with their trials found (beside the
camera tree, or under the microscope saved-data folder) they load as those trials, the imaging
offered in the review; without, each camera's recordings join back to back. Recording folders
holding more than cameras (pose, metrics, encoder) stay with the AOL camera session scanner.

A trial whose controller logged the wheel (`params.mat` `behaviour/encoder`) adds one plot row,
`encoder_velocity` in rpm, from `wheel_speed` against `wheel_speed_time` (seconds from
`STARTTIME`; on real data six times its integral follows `wheel_angle` at 6.0 deg per rpm·s),
joined back to back like the imaging. The angle is not loaded. When an AOL camera session with
an `encoder_log.txt` is already open, that log is the speed shown and the trial's is not added.

**Why.** On 2026-09-03 experiment_2 no camera folder matched a trial name; by clock 17 of 19
recordings pair (camera PC +0.71 s), one more by order, and one belongs to no trial. Placing an
off-trigger recording on the trigger would show footage up to 15 s away from the imaging as
simultaneous (rule 8). Every association is a session declaration with its evidence in the
layout warnings; the explicit Find trial / Accept alignment flow (D-202) is unchanged.

---

## 2026-10 · D-209 · Display levels for every camera, beside its zoom; snapshots export the grid as shown

**Decision.** Every camera has display levels (black point, white point, gamma), 8-bit colour
included: a 256-entry table on each channel after `rgb24` conversion, on the decode thread,
paired two bytes per lookup (3.6 ms for a 1440x1080 frame, against 5.7 ms one byte at a time) and
skipped for the identity. The control is a glyph button in each pane's zoom strip opening a
popover; the inspector's Display Levels panel edits the focused camera. Both go through
`ui/video_levels.py`, which records a `SetVideoLevelsCommand` (merging one slider's drag into one
undo step), shows the result in the decoder, the pane's pressed "adjusted" button and the panel,
and saves it in the session's existing `display_levels` field, applied as each camera opens.
**Auto** measures the last decoded frame on the decode thread, before any levels, so it works
however the camera is already adjusted; Auto and Full range are undo steps of their own. The
popover is a `Qt.Popup` frame: hosted in a `QMenu` through a `QWidgetAction` the panel came out
disabled and the menu sized itself 0x0, so the button appeared to do nothing -- tests that set
slider values directly could not see that, so the popover is tested with real mouse clicks.

A snapshot lays the cameras out as the video grid does: each pane's rectangle mapped into the
figure at one shared scale (the largest any camera needs for its own pixels, capped at 3200 px
wide), its picture -- zoom, pan, levels and overlays as drawn -- placed where it sits in the pane,
the letterbox left empty, one caption band under each grid row. The zoom readout is left out of
the picture and stated in the caption. Detached cameras, the 3D pose and the imaging picture
follow in justified rows.

**Why.** Levels were offered only for high-bit-depth greyscale, so the rig's MJPEG cameras had
none, and the hand-over to the decoder used `invokeMethod` with `Q_ARG(object, ...)`, which
PySide6 rejects ("Unable to find a QMetaType for object"): levels set in the inspector never
reached any decoder, and nothing saved them. The decode worker already guards its levels with a
lock, so the pane now assigns them directly. Snapshots scaled each camera to a common row height
from very different captures -- 1440x1080 unzoomed, 480x360 at 3x zoom -- so zoomed cameras were
stretched copies and rows did not match the window.

`session_controller.py` grows by the three lines that save, restore and reset the new field
(ceiling 847 → 850, `build_session_state` 86 → 87, `reset_session` 141 → 142,
`restore_session` 144 → 145 in `controller_private_access_baseline.json`);
everything else lives in `ui/video_levels.py`, and no private window access was added.

---

## 2026-10 · D-210 · The stimulus grid carries imaging rows and a band per sensor group

**Decision.** The stimulus grid movie's rows are chosen in its dialog from what the session has:
cameras and imaging stacks are picture rows, one cell per event column; sensor groups (one data
source each) are full-width bands beneath them. Nothing absent is offered. Defaults are the
cameras on screen, the imaging stack shown in the viewer, and the trigger channel's group with all
its streams; rows reorder within their kind, and the choices are kept for the session.

An imaging row is rendered by the viewer's own reader (`ImagingReadWorker.render`) with the
viewer's view and zoom/pan crop, the frame chosen by `frame_index_at` and held for its interval;
its frame changes drive the output schedule as a camera's do. A cell outside the stack says so.

A band shows each ticked stream in its own Okabe–Ito colour (lifted for the dark surface), named in
the band; every event thin and translucent, the stream's mean across events bold, interpolated
only where samples lie within a step. Up to four streams overlay on one y-axis; more stack in
lanes on one shared amplitude scale, overridable per group. Each band has the trigger line at
t = 0 and the moving cursor; the threshold is drawn for the trigger stream. One overlaid band
keeps the single-signal layout exactly. The dialog estimates every row's cell size and warns
below 48 px; Continue needs events and a grid that fits.

**Why.** The grid could only show cameras and one trigger trace. Events are colour-coded no
longer -- colour means the stream -- because a band of x/y/z across twelve events cannot encode
both; the faint-events-plus-bold-mean form is the standard peri-event display. The engine was
split (`stimulus_grid_layout`, `_render`, `_bands`, `_imaging`) to keep each module under 500 lines.

---

## 2026-10 · D-211 · AOL trials plot the stimulus TTL they commanded

**Decision.** The controller's stimulus trigger settings saved in each trial's `params.mat`
(`EnableInFuncProtocol`, `Delay`, `PulseWidth`, `N_Stims`, `Period`) are rebuilt into a 0/1
`stimulus_ttl` channel: low across the trial's slot, high from Delay to Delay + PulseWidth (a
train when Period is positive; `N_Stims` of 0 or 1 is one pulse), sampled at 1 kHz with each edge
an exact sample, on the trial's clock and back to back across an experiment. A trial without an
enabled stimulus is flat zero. The settings are read from the controller object's group directly
under `#refs#`; the DAQ struct's nested copy stayed at its inert default on every trial of
2026-09-03 experiment_2 while the object's copy matched `Log.txt` ("stim 1s at 4s", "0.1s"), so
it is not used. Two enabled, disagreeing settings in one trial give no stimulus and a log line.

The channel is a second channel of `AOLTrialEncoderSource` (display "Trial Signals (MATLAB)"),
because a plot source is named by one existing file and both come from `params.mat`; the class
keeps its name so saved sessions restore. Wheel speed and TTL therefore form one sensor group in
the stimulus grid, where a band now stacks streams of different units, each lane on its own scale.

**Why.** The data has no recorded stimulus edge; the controller's own settings are the best
evidence of when it fired, far better than a typed note, and the grid needs real event times. It
is labelled as commanded, not measured. Delay is assumed to count from `STARTTIME`; the
controller code would confirm it.

---

## 2026-10 · D-212 · The imaging reader follows D-062; nothing connects to a stopping thread

**Decision.** The imaging pane no longer connects `thread.finished` to `worker.deleteLater`; the
reader worker is dropped by Python on the UI thread (`_stop_worker`, `shutdown`), as D-062
requires of every worker. Stopped reader and decode threads kept alive in an abandonment set
(`imaging_pane._ABANDONED`, `video_pane._ABANDONED_DECODERS`) are released by polling
`isFinished()` on the UI thread, not by connecting a slot to `finished` after `quit()`.
`tests/test_worker_thread_teardown.py` now finds every module that calls `moveToThread` instead of
reading a fixed list, which is how the imaging pane (D-192) escaped it.

**Why.** The full suite hung in the imaging tests, under PySide6 6.11.2 and 6.12.0 alike. `sample`
showed D-062's cycle exactly: the reader thread, running its worker's deferred delete, held a
pooled signal-slot mutex inside `~QObject` and waited for the GIL in
`QThreadWrapper::disconnectNotify`; the UI thread held the GIL inside a `connect` and waited for
that mutex. Once it was `QMenu::addSeparator` colliding by address; once it was
`thread.finished.connect(...)` on the very thread being stopped, which makes the collision certain.
pytest-timeout cannot report either, because its thread needs the GIL, so a CI job would hang for
its whole timeout.

---

## 2026-10 · D-213 · PySide6 is held below 6.12

**Decision.** `pyproject.toml` requires `PySide6<6.12` and the conda recipe `pyside6 <6.12`.
CI, the release bundles and `pip install` therefore resolve 6.11.2, the version every green CI
run so far used.

**Why.** PySide6 6.12.0 (2026-10-08) hung the full suite in a way 6.11.2 does not, beyond the
D-212 case both share. Python's garbage collector, running on a worker thread, freed a widget's
wrapper; 6.12 released the GIL inside the C++ destructor, which then held
Qt's signal-slot lock and waited for the GIL in `disconnectNotify`, while the UI thread, holding
the GIL in 6.12's new deferred main-thread deletion, waited for that lock. Any thread that
collects a QObject can trigger it, so it cannot be fixed in our own code. pytest-timeout cannot
report it, because its thread needs the GIL, so a CI job would hang for its whole timeout.
Lift the cap only after a 6.12.x passes the full suite under the Windows and Linux emulation
used before a push.

---

## 2026-10 · D-214 · Every control acts or says why not: an audit of the interactive surface

**Decision.** A probe loaded the sample session into a real `MainWindow`, listed every action,
button, combo, spin box, line edit and slider (608 in the window, 716 in dialogs), triggered each
one, swept every inspector page, prop kind, dialog and context menu, and compared the window's
state before and after. These were found and fixed:

- **A pose source's Offset and Drift did nothing until the session was reopened.**
  `_on_sensor_mapping_changed` looked for plot rows, and pose sources have none.
  `ui/tracking_timing.apply_mapping` now moves its overlay and 3D readers, coverage and messages
  live, as a reopen would, recorded as one undoable change. A 2D overlay whose frame indices fit
  its camera is timed by that camera's frames (an exact mapping wins over offset and drift), so its
  fields are greyed with a tooltip naming the camera (`Sidebar.set_sensor_timing_locked`), rather
  than accepting a value that cannot move it. Overlay calibration moved from `import_controller`
  into the same module; `import_controller.calibrate_overlay_timing` still resolves.
- **Opening a video with its tracking CSV made two source cards.** A camera opening while the
  CSV was still importing at an assumed rate made `rebind_frame_indexed_sources` remove a card that
  did not exist yet and queue a second import, so both landed. A source whose import has not
  landed now stays pending and is rebound from `_on_import_finished`.
- **CSV import failed for any column without nulls when a sentinel was set**, which the import
  wizard's default (`-9999`) always is. Polars hands back a read-only view of a null-free column,
  and the sentinel was written into it in place. It is now `np.where`.
- **Right-clicking a plot row opened two menus**: pyqtgraph's ViewBox menu popped up first and
  stayed open behind the row's own, offering Plot Options (Downsample, Average, Transforms). Rows
  call `setMenuEnabled(False)`, as `axis_nav.install_menu` already does for the evidence views.
- **Fullscreen and Generate Proxy acted on the first camera, whatever was selected.** Both now use
  `_focused_video_path`; a proxy with several cameras and none selected asks which, as a nudge
  does. Fullscreen still falls back to the first camera: enlarging the wrong one changes nothing
  and the same key undoes it.
- **The Props ladder editor's commands were enabled with nothing to act on.** It shows before any
  ladder exists, and Click foothold, Save step, Remove step, Move up and the rest accepted the click
  and did nothing. They are greyed with a reason until a ladder, a selected step or clicks in
  progress exist (`PropsPanel.set_activity`, fed by properties on `PropsApp.draft`, `checking` and
  `visual_tracking`). Clear visual track and Set lap count follow the selected prop.
- **Auto levels on a camera already at full range** changed nothing and said nothing. It now says
  so on the status line.
- **Every Export… on a plot opened nothing.** The evidence views built pyqtgraph's
  `ExportDialog` as a local with no Qt parent, so it was collected as the function returned.
  `axis_nav.show_plot_exporter` keeps it on the scene's `exportDialog` slot, as pyqtgraph does.
  Plot rows gain **Export ⟨row⟩…** in their own menu through it, and the scene's stock
  **Export...** action, which raised when triggered outside its menu, is removed.
- **Changes → Delete was enabled with nothing selected** and did nothing; it is now offered only
  with a row selected.

**Why.** The tests exercised each command's own path, never the whole window as a user meets it,
so a control could be wired, enabled and inert. None of the above failed a test.

**Not changed, and why.** Props geometry fields, import-wizard fields and the Open NWB address
have no handler of their own: they are read when their Save, Import or Open runs. The source
card's kind glyph is a `QPushButton` made transparent to the mouse, an icon, not a control. The
sweep-window unit selector changes the unit without changing the duration, by design. Quit,
Delete All Cache, Show Cache Folder and the Help links were run against the test sandboxes and
work; Quit and the Documentation and Check for Updates links now have tests.

---

## 2026-10 · D-215 · The status bar shows the cache's size beside Delete All Cache

**Decision.** `ui/feedback/cache_indicator.CacheIndicator` sits in the status bar, before the
activity area: `Cache: 1.2 GB` (the whole cache folder, a hard-linked file counted once,
`cache_store.cache_size`) and an `ActionButton` bound to File → Cache → Delete All Cache. It is
measured by `CacheSizeWorker` through `_run_job` with a 2 s announce delay, so a quick measurement
never reaches the Tasks panel. It measures when first shown and again 750 ms after every other job
has finished, since imports and deletions are what change it; nothing polls the disk.

The button carries the action's own name, not "Clear": a menu item and the button that invokes the
same command are never named independently (rule 15). The cache commands' idle precondition ignores
the measuring job, which writes nothing, and `_on_jobs_changed` now re-answers preconditions, so
the button greys while an import runs and returns when it ends without a menu being opened.

---

## 2026-10 · D-216 · The cache stores what carries information; binary sources and joined cameras stay in place

**Decision.** A cache entry stores each channel's columns only as far as they carry information
(`core/channel_store.py`, `core/columns.py`), and binary sources are not copied:

- **Regular times are a grid, verified exactly.** `columns.fit_regular` accepts a grid
  (`t0 + i / rate`, `t0 + i * step`, or `(ticks + i) / rate`, the three ways loaders and decimal text
  write a clock) only when it reproduces *every* stored timestamp bit for bit, checked chunk by
  chunk. Anything else keeps the stored array, so exports write the file's own numbers and equality
  against stored times still holds. `RegularTimes` computes on access; `np.searchsorted` dispatches
  to its arithmetic.
- **Gap masks only where there is a gap**; otherwise a zero-stride view with no storage.
- **Whole numbers in 16-bit range are stored as int16** (`ChannelStage`), read back as float32.
- **Open Ephys and uncompressed NWB samples are read in place.** A loader may offer
  `in_place_channels(names) -> {name: InPlaceChannel}` (`loaders/neo_in_place.py` through neo's buffer
  description, `loaders/nwb_in_place.py` for contiguous, uncompressed, local datasets). The entry keeps
  `<channel>_layout.json` (file, offset, dtype, column, the format's own conversion steps in its own
  order and precision) and the decimated levels, built in one pass over the file's rows
  (`engine/in_place_import.py`). Values read in place are bit-for-bit what the copying import stored.
  The referenced file's size and mtime are checked before an entry is trusted.
- **Open Ephys timing comes from the data.** Every entry of `sample_numbers.npy` (or the integer
  `timestamps.npy` before GUI v0.6) is checked: consecutive numbers confirm the header grid, a drop
  dates samples by their numbers and shows as a gap. A stream without per-sample numbers is not
  read in place. (The copying path, via neo, uses the header grid only, as before.)
- **AOL cameras joined across trials are read in place.** The join writes a manifest
  (`joined.segments.json`) naming each trial file and its kept frames, counted from the file's own
  AVI index, and their timestamps (`joined.ticks.npy`), plus the per-frame sidecar as before; no
  footage is read or copied. `engine/segmented_media.SegmentedReader` (which `PyAVReader(path)`
  returns for a manifest) plays the files as one video, each through its own `PyAVReader` and
  ordinary seeks. Opening it opens no file: its frame table is the stored timestamps, a file is
  opened when one of its frames is first wanted and stays open, and decoded frames are capped across
  all files at one reader's budget. Clip export and proxy encoding read a manifest file by file. A trial whose index cannot vouch
  for every frame (not an MJPEG AVI, an empty dropped-frame entry, a count disagreeing with the
  header), or a joined frame count disagreeing with the sidecar, falls back to the stream copy.
  *Not* FFmpeg's concat demuxer: tried first and reverted, because it cannot seek these files — an
  entry without a stated duration makes the list unseekable, and with durations a seek into any
  trial after the first fails with `EPERM` (it rounds the target and its bound differently at
  1/230 s ticks), so no frame of a joined camera could be shown.
- **MJPEG-in-AVI frame tables come from the file's index** (`PyAVReader._index_table`) when it has
  one non-empty, increasing entry per declared frame — 25 ms instead of reading every frame (0.9 s
  per 370 MB trial even from memory); otherwise the full read as before.
- `_IMPORT_CACHE_VERSION` 9 → 10 and `_JOIN_VERSION` 2 → 6: existing entries are rebuilt once, on
  first open (a joined camera's rebuild now reads no footage).

**Why.** The cache was routinely larger than the recordings it was built from: a 28.8 MB Open Ephys
recording took 101.8 MB (int16 samples became floats, every channel carried an 8-byte timestamp and a
gap byte per sample) and a 120 MB NWB trace file 426.6 MB; now 1.9 MB and 18.1 MB. A 17-trial,
three-camera AOL experiment (13 GB of MJPEG on a USB drive) was copied into the cache on first open,
taking minutes and 13 GB of disk (15.5 s per camera); the first open now takes 0.1 s per camera and
the entry is a few kilobytes. Frames and frame
times are identical to the copy's (checked on that recording and in tests). Benchmarks: NWB trace import
11.8 s → 1.4 s, cached reopen 2.1 s → 0.6 s (its 0.25 s budget, missed before too, is now spent fingerprinting each cached array).

**No interactive read is slower than the copy's.** Measured against the previous layout on the same
machine: a 32-channel, 120 s Open Ephys recording imports in 0.5 s instead of 3.7–4.1 s and reopens
in 0.03 s instead of 0.10–0.12 s; a full-span plot query of all 32 channels takes 2.9–3.0 ms instead
of 3.2–3.4 ms, a 0.5 s zoom 2.6–2.7 ms instead of 2.9–3.2 ms, and 1000 cursor reads 2.0–2.1 ms
instead of 2.1–2.2 ms. On the AOL experiment a joined camera's reader opens in 0.65 ms instead of
7.5 ms, a random frame takes 2.7 ms as before, and sequential playback runs at about 400 frames/s as
before. To get there, a plot query reduces the stored integers and converts only the points it
returns (the conversion never reverses two values' order, so this is the same envelope; a negative
multiplier converts first, as before), a cursor read looks its sample up in a table of every 16-bit
value converted once, and a grid answers a single `searchsorted` in Python arithmetic.

**Costs, accepted.** A session holds the source `.dat`/`.nwb` mapped while it shows it, so on Windows
that file cannot be renamed or deleted until it is closed. A full-length scan of one channel of an
interleaved file reads every channel's bytes: 28 ms instead of 1 ms for one channel of the
32-channel, 120 s recording, from the page cache. Only background work scans whole channels (export,
synchronization, the stimulus grid); plotting reads the cached levels. An unaggregated 1 s slice
(`raw_slice`, no interface caller) computes its times and values: 0.07 ms instead of a 0.005 ms view.

---

## 2026-10 · D-217 · A recording's parts sit on its clock; the time between them is a gap

> Supersedes D-205's "an experiment's trials play back to back".

**Decision.** A session whose recording comes in parts -- an experiment's trials, an acquisition's
recordings, an NWB file's trials -- declares each part (`core.trials.Part`: name, length,
recorded start) and places them with `core.trials.place`, one placement every plugin uses. By
default each part sits at its recorded start, so the time between two parts stays on the timeline
as a gap. `Placement.BACK_TO_BACK` exists for a plugin whose format defines its parts that way;
no built-in plugin uses it except where no clock was recorded at all (AOL trials without any
`STARTTIME`, camera recordings without frame stamps), and then the layout says so. A part
without a recorded start, or starting inside the part before it, is left out and named, never
moved. The placed parts are the layout's `segments`.

AOL is not a special case of this: its trials are parts at their `STARTTIME`, and the ribbon
scan, the wheel speed and stimulus TTL, and each joined camera all use the session's stored
`trial_starts` and `trial_lengths`. A joined camera's manifest gives each file its trial's start
(`Segment.start`), so the video's own frame table has the gap too (join version 7). Sessions
saved before this stored back-to-back `trial_starts` and no `trial_placement`; they reopen back
to back, as saved. NWB declares its `/intervals/trials` table; Open Ephys declares each of
several recordings where its samples sit on the acquisition clock (a label; nothing moves).

In a gap nothing is shown. Plots already break a line across a gap (D-009), so the controller's
signals end at each trial's end: the stimulus TTL is no longer drawn low between trials, where
nothing was recorded. A video pane shows its No Footage placeholder rather than holding the last
frame, and the imaging viewer says "No imaging data at this time"; both use the same rule as the
plots (`core.trials.FrameGaps`, `GAP_FACTOR` = 10 median intervals, which `core.pyramid` now
shares). Trial boundaries are drawn at both edges of every trial. Vicon trials are not joined:
they record no clock to place them on, and their video is inter-frame, which the joined reader
cannot cut.

> Vicon placement is amended by D-218: trials are placed by their `.xcp` capture times.

**Why.** Back to back showed footage and imaging from different trials as adjacent in time, and a
level for the TTL where nothing was recorded. The real time between trials is evidence (rule 8);
a session that removes it must say so, and only a plugin whose format defines its parts that way
may.

**Alternatives rejected.** Keeping back to back for AOL because the controller's analysis joins
trials that way: that is a presentation of the analysis, not of when things happened, and the
cameras align to imaging per trial either way. Holding the last frame through a gap: indistinguishable
from footage of that instant.

---

## 2026-10 · D-218 · Streams stop where they have no data; gaps collapse for viewing only

**Decision.** A stream's Data Streams lane is its stretches of data, not one span from first to last:
between two of the session's parts (its `segments`) a stream with no frame or sample there shows
nothing (`ui/controllers/gap_view.py`, `core.trials.holes_between`). Each stream answers from its
own table -- video frames through its pane's mapping, imaging frames, a data channel's next
sample -- so a plugin gets this by declaring its parts; a stream that cannot answer is taken to
have data. Only time between parts can be such a hole: a dropout inside a part stays a data gap,
and an imported gap stamped within a second of a hole's start is that hole, not listed as a data
gap. A grouped lane (`coverage_group`) is the union of its members' stretches.

**View → Collapse Gaps Without Data** (`playback/collapse_gaps`, Preferences → Playback, on by
default) collapses the time no loaded stream has data in (`core.trials.common_gaps`, gaps of a
second or more) to a double dashed break. The overview strip and the scrub slider are drawn in
view time (`core.trials.TimeWarp`), a click or slider value on a break means the data after it, and
playback that reaches a collapsed gap goes on from its end. Master time, timestamps, readouts,
exports, saved sessions and synchronization are untouched. The plot rows draw the same view
time (amended below).

Vicon trials are placed by their `.xcp` `Capture` `START_TIME`/`END_TIME` (millisecond, every
camera agreeing; on 2026-06-25 trial 02 ran 13:59:36.246-13:59:53.424, its 3436 frames at 200 Hz).
The stamps are the capture PC's local time with no zone, so they place trials against each other
only: the layout declares no `anchor_epoch`, and the display switches to wall clock only for a
session that declares one. Each camera's trials share a lane, as do their markers. The video file
names' stamps are export times (14 s apart for 17 s videos) and are not used.

**Why.** A session laid out on its true clock showed every stream as continuous across minutes it
did not record, and asked the user to scrub through those minutes. Collapsing them by moving data
(placing parts back to back) would have changed every timestamp a user reads, exports or annotates;
drawing them collapsed changes none. Collapsing only what no stream recorded is the least-gap
stream's gaps less anything another stream recorded, so nothing loaded is hidden.

**Alternatives rejected.** A plugin-named reference stream whose gaps are collapsed even where
another stream has data: it hides data the user loaded. Splitting every lane at every gap past the
D-009 rule: a dropout inside a recording would read as the stream stopping, which is what the Data
gaps lane is for.

---

## 2026-10 · D-219 · A stream recorded in parts is one source: joined in place, any codec

**Decision.** A session whose parts record the same streams declares each stream once, as a joined
item, instead of one item per part (`loaders/joined_parts.py`). `JoinedVideoSource` reads the parts'
video files as one video in place: a cache manifest places each file at its part's start
(`Segment.start`, D-217) and stores each file's own frame and keyframe table
(`segmented_media.write_tables`), so inter-frame video (H.264) seeks through its own keyframes in
its own frame numbering, as MJPEG did. `JoinedTimeSeriesSource` reads each part with the loader that
reads one part (`part_loader`, `module:Class`) and that part's own config -- its own calibration
and video size -- moving every chunk to the part's start. Its channels are every channel any part
has, in first-seen order; a part that did not record one reads NaN there, shown as missing. Its pose
schema is every part's points. Both are built-in loaders, so sessions save and restore them by name.

Vicon is the first user: each calibrated camera's trials are one joined video and one joined marker
source (one pane, one Data Streams lane, one 3D object). On 2026-06-25 `1113_01` that is 17 trials,
46 859 frames, 16 gaps (the longest 146 s), and 68 markers -- trials 10 on track the ladder, which
02-09 did not. Opening the joined camera reads each file's index once (0.4 s for 17 H.264 files);
nothing is copied. Video lanes now honour the session's `coverage_group` too.

AOL keeps its own camera joiner (`AOLJoinedCameraSource`): its per-recording trimming to each trial
and its camera-clock offsets are rig evidence the generic joiner has no fields for. Moving it onto
`JoinedVideoSource` is possible once a part can carry a frame range.

**Why.** A session loaded file by file showed one camera as eighteen panes and one set of markers as
eighteen 3D objects, most of them saying No Footage at any instant. The streams are one camera and
one body; the parts are when it was recording.

**Amended the same day, from the first real session.** A Vicon camera runs up to six frames
(60 ms) past its capture's recorded end, so "any frame between two trials" answered yes for four
of sixteen gaps. A hole is now each stretch between two parts longer than the D-009 rule of the
stream's own spacing, from one spacing after its last sample (`core.trials.holes_between`): a
camera's run-on frames stay on screen and the minutes after them are a gap. A stream that kept
recording (more than 100 000 samples between two parts) is taken to have data, without mapping
every sample. Marker labels that differ only in case across blocks of trials (`Back2`, `back2`)
are one marker under the first spelling: two channels so named are one file on a
case-insensitive disk (macOS, Windows), which broke the import. They stay apart if one trial has
both. The joined markers' 2D overlay map (`vicon_projection_channels`) is built at scan from each
trial's own, under the same rule. Lanes take the session's name for their item
("camera 2125010 — 17 trials") rather than a file name. Holes are asked again when a video pane
finishes opening, so a camera that could not answer yet is not left looking continuous.

**Amended: the plots collapse too.** The plot pane's sweep runs in view time (`PlotPane.set_time_warp`,
given the timeline's warp whenever it changes): a page queries the master span behind its view
window, every sample is placed by `TimeWarp.to_view_array`, and the time axis labels master seconds
from the page start, so its numbers jump across a break. Everything read back out of a plot --
a click, a context-menu time, the cursor readout, the page label -- is master time
(`PlotPane.master_at`, `x_of`, `x_range`); nothing adds a position to the page start any more.
Every plugin's rows get this, because it is in the pane, not in a loader.

**Amended: frame-indexed parts and sidecars.** Pose sampled on a video's frames (frame-indexed)
is numbered on through the joined video's frames -- part *k*'s first frame follows part *k-1*'s
last, by its `frame_count` -- instead of being moved by its part's start in seconds: the video's
own frame times then place every sample, gaps included (on 2026-06-25 `1113_01`, 46 859 marker
frames on 46 859 video frames). A shift in seconds named frames the joined video does not have, so
the overlay was refused ("frame indices do not fit the video"). A tracking source's Data Streams
lane now spans where its readers put it once its camera times it, not its frame count at the
nominal rate. A source named inside a file (`a.avi/joined_parts`) keeps its sidecars beside that
file, named after both (`a_avi_joined_parts_custom_markers.csv`, `core.sidecar_names.on_disk`):
reading one "inside" the video raised NotADirectoryError.

**Amended: the subject's skeleton.** A Vicon session declares its subject's `.vsk` sticks
(`<Stick MARKER1 MARKER2>`, `vicon_session_loader.subject_skeleton`) as `SessionLayout.skeleton`,
so the 3D view draws Nexus's own bones (ten on `1113`). The joined marker source had 68 points,
past the estimator's 64-point limit, so it drew none; and an estimate across trials would join
static props (ladder, platform), which hold perfectly still and so look perfectly rigid. Without a
`.vsk` the estimate is unchanged.

## 2026-10 · D-220 · Plugin API 2: settings, pairing and trigger lines are plugin hooks; nothing in the app names a rig

**Decision.** The plugin API is version 2 (`core.source.PLUGIN_API_VERSION`), fixed from this
release; changes after it are additive. Every plugin class may declare `api_version` (default: the
running version), and the registry refuses another version with the reason in Diagnostics.

- **Settings.** A plugin declares `settings()` (`core.settings_schema.Setting`, its own keys) and
  receives their values in `configure()`. The application stores them under
  `plugins/<plugin_id>/<key>`, shows one Preferences tab per plugin, and calls `configure` before
  every drop scan and on change. `Setting.legacy_key` reads a moved value once. AOL's three
  `aol/*` preferences are now declared by the AOL scanners (`loaders/aol_pairing.py`), which share
  the id `aol`.
- **Pairing.** A layout may declare `pairing=PairingHint(epoch, finder)`; **Align → Find Matching
  Recording** asks `finder.find_partner(epoch)` on a worker and, once the match is loaded, places
  the sources `finder.partner_targets(match, loaded)` names on the first camera frame as one
  undoable command (`ui/controllers/pairing_controller.py`). This replaced the AOL-only controller,
  worker, menu action, runtime fields (`aol_camera_start_epoch`, `pending_aol_pair` → `pairing`,
  `pending_pair`) and the drop path's check for `"aol_relative_ms"`.
- **Trigger lines.** A loader declares a trigger on its channel (`ChannelInfo.trigger`,
  `trigger_for`); the import manifest keeps it (`SourceInspection.channel_triggers`) and the sync
  wizard starts from that kind. The `avialsync.triggers` entry-point group is gone: trigger lines
  come with the data in practice, and a separate plugin kind duplicated the loader. The built-in
  CSV reader behind **Open Trigger Evidence** stays.
- **Ties.** Equal top `can_open` scores are no longer decided by load order: a tied file arrives in
  the import review unchosen, and tied session scanners are named in a layout warning.
- **Switches and reload.** **File → Plugins** opens the drop-in folder, reloads plugins, and switches
  any plugin off (`plugins/disabled`, by `module:Class`; a drop-in by file name).
- **Drop-ins.** Package folders load as well as single files, registered in `sys.modules` so their
  relative imports and `part_loader` names resolve; `~/.avialsync/plugins/lib/` is importable. The
  release smoke test runs the installed bundle's `plugin-check` against a throwaway home holding a
  file and a package drop-in.
- **Checking.** `avialsync plugin-check [PATH]` (`core/plugin_check.py`) lists plugins and lays
  out a path as a drop would, checking absolute epochs, trial overlap, chunk shape and order, and
  trigger kinds.

`joined_parts._chunks` now calls a part loader's `read_all_chunks()` without arguments when that is
its signature (the D-067 contract); a joined CSV failed before.

**Why.** A new lab could not reach parity with AOL without editing the application: the pairing
search, its preferences and its state named AOL, and plugins had no way to ask for a folder. The
check and the tutorials (`docs/plugins/`, with a tested example in `examples/plugin_tutorials/`)
make the API learnable without reading a 1 200-line reference implementation.

---

## 2026-10 · D-221 · Periodic rotary calibration is generic; its source conventions are plugins'

**Decision.** `core.rotary_motion.PeriodicRotaryMotion` represents a calibrated unwrapped rotary
reading in degrees: a positive linear gain and offset plus sine/cosine correction terms for each
integer number of cycles per revolution. It is headless and has no rig, camera, encoder-file, or
prop name. The generic model deliberately has no direction: a prop binding owns direction because
the visible prop's video checks establish it. `EncoderBinding.motion_model` therefore applies the
binding's independently verified `sign` to the entire calibrated relative turn, and the wheel
display samples both readings through its live `TimeMap` at the displayed frame as before.

The optional model persists with the binding in the canonical prop sidecar as a versioned
`[encoder.motion]` `periodic_rotary` table and `[[encoder.motion.harmonic]]` records. A model that
cannot be understood makes only that prop record damaged, under the ordinary sidecar rule.

An AOL plugin is responsible for importing its encoder file and model JSON, converting its units,
phase and sign convention into this representation, proposing/reviewing calibration data, and all
camera geometry correction and paw-contact analysis. Core does not parse an AOL artifact or infer
that a source should receive this model. Other plugins may construct the same generic model from
their own evidence.

**Why.** Periodic encoder error and a video-verified direction are reusable moving-prop concepts;
AOL's model-file schema, named cameras, contact classifier, and rig calibration workflow are not.
Keeping that boundary lets a plugin use the handoff's encoder correction without making every
AvialSync source look like an AOL wheel.

**Alternatives rejected.** A single AOL-only calibrated-wheel class: it would duplicate the
existing live mapping, checks and prop persistence. Putting source direction inside the generic
transfer: a copied model could silently contradict the visible prop, while the current check flow
would no longer be able to settle its direction.

---

## 2026-10 · D-222 · Later-frame bar clicks fit a generic, explicitly accepted rotary transfer

**Decision.** `core.rotary_calibration` owns `RotaryObservation`,
`RotaryCalibrationProposal`, and `fit_periodic_rotary()`. The fitter receives only unwrapped
readings and cyclic output angles; it has no camera, wheel, source-path, or rig knowledge. It fits
positive gain plus an evidence-supported number of periodic terms under both directions, records
the cyclic residuals, and returns a proposal rather than changing any prop. Because identical bar
ends expose rotation only modulo one pitch, the gain is constrained to the supplied coarse transfer
by default (±15%); a substantially different ratio remains an explicit user declaration, rather
than an arbitrary full-turn alias selected by an optimiser.

`core.wheel_check.motion_observations()` is the wheel adapter: a later-frame bar-end click is
resolved against the accepted wheel geometry modulo one bar pitch. The same durable `WheelCheck`
records used to verify direction are the calibration evidence. The UI exposes **Collect Rotation
Clicks**, **Fit Rotation**, and **Apply Proposed Fit**. Fitting is a registered worker; only the
last action changes `EncoderBinding`, through one undoable `SetWheelCommand`. More or changed
evidence invalidates an unaccepted proposal. The panel selects no harmonics below 7 observations,
one with 7–10, and two with 11 or more; the generic fitter independently rejects insufficient or
rank-deficient evidence.

`RotaryHint` may carry a generic model/sign proposal from any session plugin. It follows the same
review path and never changes a wheel at import or placement time. AOL's `wheel_rotation_v2` JSON,
radians, sign convention, and optional model-path preference remain wholly in
`loaders/aol_rotary_calibration.py` and the AOL settings hook. Its nonzero timing lag is refused
as a rotation model: a timing correction belongs in the source mapping where it remains visible.

**Why.** A user can correct encoder movement from visible bars across frames without an AOL-only
workflow, while still seeing precisely what evidence was used and deciding whether to accept the
result. The generic core stays reusable for another rotary prop or plugin; source-specific model
contracts remain source-specific.

**Alternatives rejected.** Applying a fit as soon as it converges: it would silently alter a
visible prop on ambiguous cyclic evidence. Storing a second kind of calibration click: it would
split identical bar-end evidence across two persistence paths and make later review less reliable.

## 2026-10 · D-223 · Rotation evidence is a saved visual alignment, not a bar-end click

**Supersedes** D-222's evidence source (the fit, review and apply path is unchanged).

**Decision.** While a wheel's **Adjust Rotation** is on, its row shows a **Visual rotation** slider
(±½ bar pitch). Sliding turns only the drawn bars on the shown frame (`WheelState.rotation_preview`,
presentation state, no document mutation). **Save Frame** records one
`RotaryObservation(reading, (encoder turn + adjustment) mod pitch, evidence_index=frame)` in
`EncoderBinding.rotation_observations` as one undoable `SetWheelCommand`; saving the same frame
again replaces it. Saved alignments persist in the prop sidecar as
`[[encoder.rotation_observation]]`. While adjusting, a saved frame is drawn at its saved angle and
the slider shows its offset from the current transfer, derived rather than stored, so it stays
correct after a fit is applied. **Fit Rotation** passes those observations straight to
`fit_periodic_rotary()`; the worker needs no cameras or geometry. `WheelCheck` is direction
verification only. Re-placing a wheel drops saved alignments: they are poses of the old geometry.

**Why.** The user judges the whole wheel against the footage instead of hitting one bar end in one
camera, and the evidence is already in the fitter's own terms, so any rotary prop that can draw a
pose can reuse the flow without a prop-specific adapter.

**Alternatives rejected.** Keeping bar-end clicks as evidence: a click resolves only through one
camera's projection of one end, and cannot express "the whole wheel looks right here".

## 2026-10 · D-224 · The AOL rig's wheel model is its wheels' default rotation transfer

**Amends** D-222/D-223 for one case: a plugin model declared as the rig default.

**Decision.** `RotaryHint` gains `motion_default` and `motion_source`. When a wheel is placed on the
hinted channel and source, a default model is applied right after the placement as its own
undoable `SetWheelCommand` (Undo leaves the wheel on its plain ratio); a re-placed wheel that
already turns by a model keeps it. A non-default hint is still only a reviewable proposal. The
binding records `motion_source`, persisted as `source` in `[encoder.motion]`, and the wheel row
names it with a warning that it holds only while cameras, wheel and encoder are unchanged.

The AOL plugin builds in the rig's `wheel_rotation_v2` model (`aol_rotary_calibration._DEFAULT_MODEL`,
from the wheel-calibration tool's `data/encoder/model.json`: geometry `7c55238f…`, 3186 clicks,
lag 0 and gain 1 fixed at hardware values, phase and two periodic terms fitted) and marks it as
the default. The **Wheel calibration model** setting replaces it with a refitted file. Every other
prop starts on its plain ratio and is calibrated by saved visual alignments (D-223).

**Why.** The AOL rig's encoder correction is already measured on thousands of clicks; asking each
user to re-derive or re-apply it per wheel adds work and error. Recording the provenance keeps a
silently stale default visible.

**Alternatives rejected.** Applying it inside the placement command: Undo would remove the wheel
rather than the model. Defaulting any plugin model: only a rig plugin knows its model is the rig's.

## 2026-10 · D-225 · An AOL encoder is timed by its counter, not its wall clock

**Decision.** The AOL session passes the cameras' shared first-frame time to the encoder loader
(`camera_start_s`, seconds since the session's midnight). The loader finds the counter's camera
window (the first reset, when the cameras start, to the second, when they stop) and times every
sample in it as that start plus the counter in microseconds -- the definition the
wheel-calibration analysis (`src/core/encoder_clock.py`) fits against. Samples outside the window
keep their wall-clock spacing, shifted by the window's median wall-to-counter difference, and any
that would step behind the counter window are dropped. A log with no reset, or a manual import,
keeps the wall clock.

**Why.** The wall-clock column is when MATLAB wrote a line. On 2026-05-08 09-35-24 it runs 120.9 ms
behind the counter (118.8-124.8 ms, drifting 0.9 ms/min), so the wheel lagged the video by about
43° at one turn per second, and a rotation fit absorbed part of it as an 11 % gain error. The
same millisecond stamps several samples, so deduplication also discarded a third of them
(41 199 of 60 668 kept); the counter keeps every sample. The AOL wheel model (D-224) reports a
residual lag of -0.10 ± 0.15 ms on the counter clock.

A saved wheel whose model is not the rig default is offered that default for review when the
session or its props load; it is never applied over a saved model. Fit Rotation now fits against
the reference frame's reading through the encoder's current mapping, the reading the bars are
drawn from.

## 2026-10 · D-226 · The AOL rig's calibrated wheel, camera correction and interpolated encoder

**Decision.** The AOL plugin embeds the wheel-calibration analysis's published geometry bundle
byte for byte (`loaders/aol_rig_bundle.py`: `calibration.toml`, `projection_model.json`,
`wheel_geometry.json`, base64; SHA-256 `7c55238f…`, the fingerprint the default wheel model names).
`loaders/aol_rig.py` turns it into generic types:

- **Camera correction.** `CameraModel.correction` is an optional `ImageCorrection`:
  `pixel = A·p + r(A·p)` after the lens model, `r` a thin-plate spline through control pixels
  (scipy's `RBFInterpolator`, pixels / 720), exactly the analysis's `ProjectionCamera`. `project()`
  applies it and `normalise()` inverts it, so triangulation and every overlay go through it.
  `SessionLayout.camera_corrections` carries each correction with the native camera it was fitted
  on; a loaded calibration takes it only on a camera whose intrinsics, distortion and pose match
  (`same_native_camera`; the image size may differ). Only SideCam is corrected.
- **Rig wheel.** `RotaryHint.geometry`/`geometry_source` carry the published wheel when the
  configured model was fitted on this bundle. **Use Rig Wheel** (a row button, and an offer when a
  session loads) builds the wheel with no clicks: the geometry has bar 0 at the model's absolute
  turn 0, so it is turned by the model's angle at frame 0 and every later frame draws at exactly
  the analysis's `wheel_angle`. One undo step; `Wheel.source` records it and is saved.
- **Re-anchoring.** As the analysis's `geometry_bundle.load_geometry` does, the published bar 0
  is turned by the reference trial's encoder reading at the reference time (53.9225°, the first
  sample of 09-35-24's counter window) minus the model's encoder reference (49.5058°): 4.4168°.
  Missing it drew every bar 0.61 of a pitch off, between the rungs.
- **Encoder reading.** The wheel reads the encoder interpolated between the samples either side
  (`MappedChannelReader.interpolated_sample_at`), as the analysis's `np.interp` does, refusing
  coverage and gaps as before. This supersedes reading the held sample the Values tab shows.
- **Per-camera time.** Each pane's bars are drawn at that camera's own frame time; the three AOL
  cameras expose up to 0.67 ms apart.

**Verified** against the analysis code itself on 2026-05-08 09-35-24 (its vendored core, its
`load_projection`, `encoder_signal` and `wheel_angle`): all three cameras' projected bar ends
agree to 1e-8 px on frames 1-13843. Frame 0 differs by 0.05°: the analysis clamps to the first
counter sample, 1.1 ms later, where AvialSync interpolates from the sample before it.

**Why.** The rig's wheel, camera correction and rotation model were fitted together on 3186
clicks; reproducing them exactly is what makes AvialSync's wheel the analysis's wheel. A clicked
wheel through the uncorrected SideCam differed by 5 % in radius and up to ~100 px in SideCam.

**Alternatives rejected.** Package data files: three packaging routes and a byte-exact
fingerprint across Git line-ending rules; a module needs none. Applying the correction to the
wheel overlay only: markers and tracking in SideCam would disagree with the wheel they touch.

## 2026-10 · D-227 · Every moving physical prop has explicit video-alignment evidence

**Decision.** Wheel, belt, and ball are the moving built-in physical props. Each keeps raw,
saved video evidence, builds a non-mutating correction proposal in a registered worker, reports
its pixel residual, and changes a prop only when the user explicitly applies that proposal through
one undoable command. This is the required shape for a new moving prop as well; static supports
such as ladders need no motion-alignment control.

For a channel-bound belt, at least three checks spanning displacement fit only its reference
distance and distance-per-reading. The scale is bounded to ±25 % of the declared physical-unit
conversion: a gross unit or geometry error must be corrected as such, rather than selected as an
arbitrary fit. For a channel-bound ball, at least three informative checks fit one fixed quaternion
sensor-axis correction by conjugating the relative orientation. Its reference pose therefore stays
where the user bound it. Rank-deficient or insufficient evidence produces an explanation, never a
correction. The proposal, raw checks, and its accepted correction persist in the prop sidecar;
unaccepted proposals are discarded when their prop changes.

Video alignment does not move declared geometry or alter a source TimeMap. Geometry and timing
remain independently visible facts, and a user fixes either one explicitly. The existing visual
only belt/ball tracks remain their own raw-click evidence adapters (D-157, D-162); they are not
silently converted into a channel binding.

**Why.** A channel that drives an otherwise correct drawing can have a phase, physical scale, or
sensor-axis mismatch. Treating saved video checks as evidence lets the user tune it against footage
without turning an optimisation result into an invisible source or geometry change.

**Alternatives rejected.** One generic visual slider for every prop: a belt's phase/physical scale
and a ball's coordinate axes have different identifiable parameters, and a slider could imply that
an unconstrained direction had been measured. Automatic acceptance after a fit: it would silently
change an apparatus from limited or ambiguous video evidence. Reusing visual-only track clicks:
that would conflate two distinct motion authorities.

## 2026-10 · D-228 · Running versions and benchmark work must identify what executes

**Decision.** About, documentation, and export provenance use the running
module's `__version__`; release checks still require that value to agree with
package metadata. Editable metadata is installation history, not runtime truth.
Plot measurements show their panes, prepare nonempty pages from live channels,
and install every measured row. Correctness tests verify the measurement setup.

**Why.** A 0.1.11 checkout reported 0.1.9 from stale editable metadata. Hidden
resize calls and a released worker snapshot made benchmarks pass without their
named work. No performance ceiling or golden timing assertion is relaxed.

**Alternatives rejected.** Reinstalling metadata on every edit, benchmarking
hidden widgets, or preserving a cleared worker snapshot just for measurements.

## 2026-10 · D-229 · Export provenance reconstructs the evaluated clock mapping

**Decision.** Provenance v2 records source identity and explicitly sampled
content fingerprints. Mapping records preserve declared and effective offsets,
reference time, drift, and exact knots; their headless parser validates them.
Conversions run on workers. Data exports retain accepted raw matches and
precision facts from the request-time snapshot, and blocks name their source id.

**Why.** Mappings differing by 100 ms exported identical offset/drift metadata;
equal filenames also left CSV blocks indistinguishable. Playback timestamps and
the user's acceptance flow are unchanged. The existing cache fingerprint is
reused, with its limited sampling strength named rather than overstated.

**Alternatives rejected.** Inferring a mapping from two scalar parameters,
serializing million-frame evidence on the UI thread, or inventing confidence
when no accepted evidence exists.

## 2026-10 · D-230 · Cache generations have cooperative ownership across processes

**Decision.** Reader pins hold shared OS leases and replacement/eviction holds
an exclusive lease, acquired without waiting. POSIX uses flock; Windows uses
LockFileEx with explicit shared/exclusive and immediate flags. One process shares
its base-entry lease across readers and edited generations. Published pyramid
readers retain their generation, and managers retain ownership of active stages.
Edited readers also share a generation-specific lease; pruning takes that lease
exclusively while retaining a shared base lease. Unrelated live readers can
therefore coexist with pruning without allowing a base replacement underneath it.
Workers lease emitted import/materialisation results. UI readers clone that
ownership without filesystem calls, and delivery pins are explicitly released
after adoption or abandonment. Cached-generation discovery stays on the worker;
undo to the original uses the base generation already owned by live readers.

Coordination files remain under the cache root, outside source entries, and are
never unlinked by cache eviction. Their stable inode/handle is the authority;
the OS releases abandoned leases after process exit. Authored files and source
recordings are neither locked nor written. No dependency is added.

**Why.** Thread-local reservations let a second application replace or evict
an entry the first was still reading. Active stages were also removable while
their import ran. Nonblocking leases preserve the prior valid generation and
the existing informational "in use" outcome rather than waiting on the UI.

**Alternatives rejected.** PID files with stale-owner guesses, deleting lock
files during cleanup, blocking acquisition, or treating a process-local lock
as cross-process ownership.

## 2026-10 · D-231 · Workload measurements isolate preceding test garbage

**Decision.** Collect prior-test cycles before constructing the representative
workload window. Keep garbage collection active during loading and measured
interactions, and retain every existing block and tail assertion.

**Why.** The base macOS/Python 3.11 workflow reported a 1,015 ms resize stall.
Profiling the complete local suite found generation-2 collections lasting
0.87–1.06 s and reclaiming more than 100,000 objects from previous test windows.
A resize's allocations could trigger that unrelated cleanup. The isolated test
and full Python 3.11 run passed without weakening the responsiveness contract.

**Alternatives rejected.** Increasing the stall budget, disabling GC while the
workload runs, skipping the platform, or automatically rerunning a red workflow.

## 2026-10 · D-232 · Window responsibilities compose through explicit inputs

**Decision.** Keyboard action/focus policy, feedback presentation and workspace
assembly each have a bounded component. They accept existing widgets, shared
state references and named callbacks; they never import the application window
or acquire its private facade. A built-in Qt window/widget interface is used
only for Qt ownership and public geometry/action methods.

MainWindow keeps its real event/slot receivers and instance extension points.
Delegated calls resolve live window hooks at call time. The keyboard builder
shares the actual action list, letter set and master clock; the workspace shares
one proportion store and one resize timer. Compatibility handles name those same
objects. JobManager and `_run_job` remain the sole background-work authority.
The delayed startup diagnostic callback is also anchored to its Qt owner.

**Why.** The window shrinks from 3 893 to 3 440 lines, and its constructor from
568 to 508. Controller ceilings tighten to those sizes; the obsolete long
shortcut-function allowance disappears. This is the bounded migration D-148
calls for; its under-1 000-line end target remains open.

**Alternatives rejected.** Slot mixins, partial-bound worker callbacks, another
action table or clock, a whole-window context under another name, and retaining
the old size ceilings after extraction.

## 2026-10 · D-233 · Quality measurement counts every executable core path

**Decision.** Core strict type options are explicit in the project config.
Coverage excludes declaration stubs, never functions with variadic tuple
annotations or executable ellipsis slices. The coverage checker requires all
core modules and complete integer line/branch counts, separately from the 80%
overall requirement. Tests must cover real contracts rather than lowering
thresholds or adding exclusions.

**Why.** The previous ellipsis regex excluded real functions, class fields and
array indexing. Validation tests also exposed silently truncated fractional
indices and unsigned index wraparound; both now fail instead of selecting the
wrong sample. Unknown plugin roles retain worker ownership until their fallback
plot rows take it. Container-backed provenance names the actual container and
directory fingerprint algorithm without presenting an inode size as data size.

**Alternatives rejected.** Rounded percentages as an acceptance test, omitting
unimported modules, broad exclusions, accepting malformed indices, or releasing
a delivery lease based only on a nonempty role string.

Validation also fixes UTF-8 and malformed-group recovery in optional sidecars,
overflowing frame indices in marker/corrected-pose readers, rounded timestamp
searches, inverted envelopes under negative unit conversions, and a document
whose save point was evicted incorrectly becoming clean after undo.

Redundant checks are removed only where an existing invariant proves the
alternative impossible: immutable prop constructors own binding/mark/direction
validation; a third valid tracking sample has two lookbacks; affected edit names
come from the supplied schema; skeleton costs admit only finite positive lengths
and finite edges have a predecessor; a known low clears pulse uncertainty; and
the marker writer filters immutable camera observations before grouping them.
Private assertions retain these internal contracts. Cache retries retain the
same five attempts and four delays in a flow the type checker can prove returns.

## 2026-10 · D-234 · CI uses tested runtime and isolated-build dependency sets

**Decision.** Interpreter-specific constraints pin the project's runtime,
dev/docs extras and bundling/build dependency closure, including platform-only
packages. CI, release quality, documentation, distributions, wheel smoke and
bundles use both runtime and isolated-build constraints and a constrained pip.
Cache keys include the constraint files. Hosted docs use the same 3.12 set.
Normal package installation retains pyproject's ranges and Qt's upper bound.
No direct dependency or system-install requirement is introduced.

The full three-OS/two-interpreter correctness matrices remain. Linux/3.12
collects coverage and enforces 80% overall plus every core line and branch;
other jobs avoid that duplicated measurement cost. Strict core typing is
explicit, benchmarks remain local, docs build with warnings as errors, and
all three release artifact builds and native xcb smoke remain required.
Every apt install excludes recommends, including the native-display smoke.

**Why.** Unbounded fresh dependencies changed CI independently of source,
including NumPy type behavior and Polars versions. All six binary-wheel
resolution reports for the initial sets contained only pinned dependencies.
Build constraints separately pin hatchling; pip 26.2 stopped applying runtime
constraints inside isolated builds. The wheel smoke checks out the constraints
but still installs and imports the built wheel in a clean virtual environment.

**Alternatives rejected.** Freezing unrelated personal-environment packages,
pinning only direct dependencies, weakening the supported matrix, treating
cross-platform resolution as native execution, or globally pinning user installs.

## 2026-10 · D-235 · Culled plot rows defer cursor pixels, never clock state

**Decision.** Cursor ticks update only row data items currently drawn. Culling
restores cursor and sweep pixels from the existing SweepWindowControl before
revealing a row or capturing every row. It stores no second time and preserves
the same phase through collapsed gaps, page boundaries and snapshots.

**Why.** The isolated 128-channel interaction workload measured a 2.79 ms
mean cursor callback despite most rows already being culled. Updating invisible
graphics paid their geometry cost anyway. Skipping those pixels lowers the
typical callback while scroll/capture tests protect exact restoration.

The certification harness generates a bounded four-channel 50 kHz int16 CSV
of at least one billion bytes, then measures each workload in its own process.
It records p50/p95/p99, every delivered heartbeat gap and process peak RSS;
fixture-generation memory is outside the application process. Painted-frame
identity comes from widget grabs and the fixture strip, not the decoder buffer.
The 1 GB import uses one cold measurement; five reopens and sixty interaction
rounds supply distributions. Native compositors, a 16 GB host and private field
recordings remain external checks; an offscreen result never claims them.

Tight-loop cursor benchmarks explicitly make each tick eligible for pixel
updates and assert the final cursor/sweep position. Otherwise the 30 Hz throttle
makes nearly every round measure only its early return. The four-channel tick
also installs real readout readers and camera rows. The 180 M-sample fixture
moves the entire tail after its gap forward, preserving chronological order.

**Alternatives rejected.** Raising the cursor budget, measuring empty/hidden
panes, disabling GC during interactions, dropping hidden-row correctness, or
presenting one cold import as a statistical distribution.

## 2026-10 · D-236 · Linked plot ranges synchronize after complete resize geometry

**Decision.** `PlotStackView` blocks link-geometry calculations only while Qt
resizes the entire row stack, restores every previous block state in `finally`,
then invokes the existing ViewBox links once against complete geometry. It
does not replace the links, introduce another range store or suppress signals
needed by axes. Row ownership is initialized before graphics construction.

**Why.** A deterministic first-resize benchmark exceeded 30 ms. Profiling
found 637 linked-range calculations for 128 rows: the master's resize aligned
children against old geometry, then each child's resize undid that calculation.
A regression test first observed a 10-second window briefly published as
16.81 seconds. Deferring only the geometry calculation removes those transient
ranges and duplicated work. Tests also preserve externally blocked links and
restore them after an injected layout error.

Restoration also follows the link calculations themselves: pyqtgraph releases
its target's block unconditionally, so synchronizing an unblocked child must
not clear an externally blocked master. A test uses live linked ViewBoxes to
cover that library behavior, in addition to the injected-layout tests.

**Alternatives rejected.** Raising the resize ceiling, calibrating on a no-op,
warming away the first real resize, disabling all ViewBox signals, unlinking
rows, or synchronizing through a second duration authority.

## 2026-10 · D-237 · 3D controls share video styling and expose a separate label layer

**Decision.** All 3D controls sit below the scene, aligned with the video tools;
there is no top header band. The bottom row uses the existing video-toolbar
glyph helpers for Display, reprojection, and Fit View, with a cube-to-flat-frame
reprojection symbol and inward focus arrows distinct from fullscreen. Display
opens a native popup frame like camera levels, with separate skeleton, drawing, thickness,
and unit fields. Thickness is numeric; zero still means lines and positive
diameters still mean shaded tubes. The Lines/Tubes selector follows that value
and remembers the last positive diameter for returning to tubes. Detected
bones remain dashed. Popup widgets inherit the selected font and palette.

The registered `tracking.3d_point_labels` layer controls tracked body-part
names in both the 3D widget and snapshots. It defaults on to preserve the
existing view, supports no per-camera override, and is independent of video
body-part names. The Display checkbox follows its live View → Overlays action;
the existing command bus supplies undo, dirty state, and session persistence.

**Why.** A thickness spin box carrying its label, value, and unit suffix made
the controls too wide to inspect without resizing. Its zero-value text also hid
the drawing-mode choice in a numeric field. Moving appearance into a labeled
popup keeps view commands visible and leaves more space for the scene. A
QScrollArea does not forward a changed content height hint after font/layout
changes; the footer now forwards those events and reserves scrollbar height
only when the compact row actually needs it.

**Alternatives rejected.** A different tool-button style for the 3D pane,
restyling controls through QSS, interactive QWidgetAction menus with native
disabled/sizing problems, top control rows, and coupling 3D labels to the
video label preference.

## 2026-10 · D-238 · Every physical prop exposes shared Save and Remove record actions

**Decision.** Wheels, ladders, belts and balls expose visible Save and Remove
buttons from `PropRecordActions`. Their live actions own labels, tooltips and enablement.
Whole-prop removal is a visible choice in these editors, rather than an overflow-only choice;
the user explicitly requested it for every saved apparatus. Removing individual steps or
clearing motion evidence retains its existing specialized control.

`PropsApp` owns whole-record acceptance, explicit re-saving and removal. Equal declarations
retry the sidecar write without adding an empty undo command. Changed declarations retain
their before/after inverse command. Wheel and ladder mutation adapters delegate to the same
typed physical-prop store and persistence funnel; wheel removal retains its verification and
rotation cleanup. Specialized step, fitting and calibration commands stay specialized and
still reach that shared store and background sidecar queue.

**Why.** Automatic saving left accepted ladders and wheels without an explicit Save control,
and an unchanged belt/ball Save added undo history while failing to retry an unsuccessful disk
write. Saved apparatus removal was also harder to find for some kinds. Shared presentation
and routing keep these operations consistent without accepting incomplete camera evidence.

**Consequences.** Placement drafts still require Save step or Done Labelling. Re-saving an
accepted record is persistence only; it does not change evidence or create an undo entry.
Removal remains undoable and writes a removal record so reopening does not resurrect it.
The authoritative format and recording-folder location are unchanged (D-155, D-156, D-160).

## 2026-10 · D-239 · Ladder spacing supports first/last anchors and neighbouring rungs

**Decision.** The current Props inspector offers two explicit spacing modes. First and last
steps fills between the observed endpoints; the requested count includes both. Endpoints may
be single footholds or full two-ended rungs. Two neighbouring rungs retains extension from
adjacent full rungs. The chosen mode and count are saved in the current prop record, version 2.
Per the user's instruction, only the current record format is supported; no legacy reader,
migration, or compatibility aliases are introduced.

One-point image anchors define equal image spacing only, shown as estimated 2D guides. Solved
anchors define equal physical spacing, projected into each camera afterwards. Full rung ends
determine a perspective plane in each shared view. Observed steps replace matching estimates;
generated guides never enter the observation list or acquire invented camera clicks or depth.
The renderer shares the same layout calculations in camera and 3D views.

The spacing component and controller share seed selection and readiness. The total survives
collecting and saving endpoint clicks. A complete pending endpoint is accepted only by an
explicitly named Save step and fill between / Save step and extend rungs action; incomplete
or corrected steps must be finished or cancelled first. Saving the observation and changing
the layout retain their separate inverse commands.
Changing the total keeps accepted anchor ids, so adding an irregular intermediate observation
does not silently replace the far endpoint.

Every kind now uses one Saved selector and one shared Save / Remove area.
Wheel details follow that selection. Duplicate kind-specific record buttons and aliases are
removed; geometry and motion controls remain specialized. The ladder footer keeps its guide
link and action menu; the duplicate legend and More toggle are removed. Footer widgets are
never relocated into another layout: a retained QWidgetItem wrapper stayed valid after Qt
deleted its item during such a move, exposing stale binding state in long local test runs.

**Why.** A user clicked the first and last footholds and expected a total of 30 steps, while
the previous command required two neighbouring full rungs. It remained clickable with the
wrong evidence, reset the unapplied count during edits, and did not accept the pending last
step. Repeating Save/Remove buttons inside each editor also crowded the inspector.

**Validation.** Ground-truth fixtures cover thirty-step image and 3D fills, full-rung
perspective, observed intermediate replacements, unknown/coincident anchors, mode persistence,
pending-click acceptance, undo/redo, selected-wheel removal, and compact layout. Both layout
modes retain the 2 ms prop frame budget in a thirty-step microbenchmark.

## 2026-10 · D-240 · Prop evidence keeps one reference frame across camera exposures

**Context.** Camera canvases receive their own frame's presentation time on the master
timeline. Looking up the reference camera at a slightly earlier camera exposure selects
the preceding reference frame. Wheel click labels and saved belt/ball mark labels then
disappear from those cameras, or appear one frame late; an unbound saved wheel can
also disappear on its reference frame.

**Decision.** Camera prop rendering names shared reference frames and rotation evidence
through the existing reference-pane lookup at the live master cursor. Wheel motion
sampling and belt/ball click-frame checks retain each camera's own presentation time. 3D
rendering continues to use its supplied master cursor. No exposure tolerance, fabricated
click, independent camera clock, or accepted evidence change is introduced.

Prop-only canvases request repainting on presented-frame updates while their registered
prop layer is visible, just as tracking and wheel canvases do. `PropsApp.refresh` installs
that source only while a non-wheel prop or unfinished prop placement exists; removing
the last prop restores the empty-session repaint fast path. Later panes inherit the
currently installed source through the grid's existing held-overlay routing.

**Validation.** A synthetic calibrated three-camera UI regression uses 5 and 10 ms
exposure differences and real frame lookup/overlay routing. It checks painted wheel
labels, undo/projection state, leaving and returning to the reference frame, unbound
saved wheels, belt/ball click labels, visible/hidden prop-only repainting, and source
activation/removal for saved props and unfinished placement.

## 2026-10-16 · D-241 · Alignment review fits the screen and preserves its evidence

**Context.** The alignment popup needed more height than a laptop screen; More and result
text expanded it further. Setting changes could leave an old proposal acceptable, manual
edits discarded nonlinear timing, and reference edits left dependent confidence claims live.

**Decision.** Settings scroll within a screen-bounded, responsive non-modal dialog. Status
and acceptance stay visible. Manual values, recorded events and explicitly paired visual
observations have separate contextual controls; correspondence, residual and coverage views
share space as tabs. Their X ranges share numeric time, since Qt hides inactive tabs and
pyqtgraph's geometry-based link otherwise stretches their domain. Every parameter change,
worker revision mismatch or live-clock mismatch invalidates acceptance.

Explicit visual correspondence is an additive evidence route: one pair places a source, two
determine a rate without checking it, and extra observations expose residuals. Sparse explicit
pairs remain unvalidated but applicable. This does not weaken D-201: local video/image axes
alone remain invalid references for automatic matching, and exact frame identity still needs
declared measured exposures. Imaging targets use the same install/accept/undo path as video.

`TimeMap.adjust_mapping` composes scalar corrections before immutable nonlinear evidence;
ordinary setters and `set_mapping` retain their replacement contract. Original adjustment
anchors survive copies, exports and session reload. Commands retain inverse values and only
the changed evidence annotations, sharing arrays rather than taking document snapshots.
Reference changes recursively mark dependent records for review; acceptance of a replacement
mapping does the same. Positive offset means earlier placement, and nudge labels agree.

Timestamp resolution joins residual, unsupported-gap and extrapolation checks; no result
certifies unmeasured hardware latency. Trigger files expose time units, sampled/event mode,
threshold and debounce, including timestamp-only CSVs. Reports are atomic exports on registered
workers and say whether saved match evidence is complete. New session fields are additive with
defaults for older records; no plugin dependency or required provider hook is added.

**Alternatives rejected.** Growing the window to its content, hiding Accept inside the
scroll area, a modal review, replacing an exact mapping for a nudge, copying exact arrays per
edit, and presenting one/two observations or perfect sampled residuals as verified precision.

**Validation.** Ground-truth core and Qt regressions cover small screens and expanded controls,
stale results, explicit pairs, sample resolution, forced exact extraction, dependency undo,
imaging acceptance, nonlinear save/reopen, and report serialization. Golden sync assertions
remain untouched; alignment preview and adjusted exact-lookup benchmarks retain timing budgets.

## 2026-10-16 · D-242 · Alignment has one next action and session-scoped setup memory

**Context.** A screen-bounded popup still asked users to manage two stacked scrolling regions,
multiple equally visible actions, technical method names, and ambiguous recording filenames.

**Decision.** Choose recordings before the method. Availability may suggest recorded signals,
visual events or manual adjustment, but never establishes exposure wiring or shared events.
Session labels and shortest distinct parent context name recordings; persistent ids do not change.
Narrow windows use full-height Settings/Results tabs; wide windows show those same widgets side
by side. Resizing and font changes reparent the pages without refitting or recreating evidence.

Preview is the primary footer action until a current proposal can be applied; Apply then takes
its place. The result leads with recording, movement and precision. Detailed diagnostics have
their own expansion; verification and export are secondary menus. Return on the dialog never
implicitly accepts an asynchronous result. Focused Preview/Apply and ordinary button activation
remain available. Manual drift is expandable, with its current value stated while collapsed.

Window size and expansions belong to hidden entries in the settings schema. Method/source
selection belongs to the current SessionRuntimeState generation. Neither restores proposals,
paired observations, thresholds, manual values or exposure declarations. A different session
generation invalidates an old dialog even if source paths and scalar mappings happen to match.

**Alternatives rejected.** Two stacked scroll regions on narrow screens; duplicating controls
between layouts; restoring a last-used fit or strobe checkbox; hiding a nonzero drift correction;
selecting methods by filename or treating an availability suggestion as measured evidence.

**Validation.** Qt regressions cover page ownership, fonts, primary actions, keyboard acceptance,
duplicate names, session labels, hidden drift, UI preference isolation and generation changes.
Existing sync and golden assertions remain in place; no fitting or timeline algorithm changes.

## 2026-10-16 · D-243 · Alignment results are judged over the overlap and say why

**Context.** A UI/UX review against the D-242 dialog found it misreporting its own state: a fresh
dialog said "the previous result is out of date" before any preview, stale plots stayed drawn as if
current, a refusal opened Advanced matching instead of the reason, an exact fit read "0 s (derived
from pulse spacing)", widening a narrowed dialog left only its footer, and focus scrolled the
settings sideways with no bar to scroll back. The match rate counted every reference event, so a
camera that ran for a fifth of a DAQ session and matched all it recorded was refused.

**Decision.** `SyncFit.overlap_reference_count` counts reference events that land inside the target
recording once mapped (`core.sync.overlap_count`, with the search tolerance as margin), and
`match_rate` divides by it when measured. A wrong-rate commensuration still maps most reference
events into the recording and still fails `MIN_MATCH_RATE`; only events the target could never have
recorded leave the denominator. Records gain the field additively (zero = not measured, the old
denominator). `with_precision` stores `precision_shortfall`, the first failed check in plain words.

The result shows a quality line (matched/possible, RMS and worst residual, drift, coverage,
precision and its shortfall) without expansion; movement is stated at both ends when drift makes
them differ. Stale state is reported only when a result existed; stale plots are marked, not
erased. Tolerance and precision are shown in milliseconds (`ui/ms_spin.py`, value still seconds).
The reference threshold defaults to the signal midpoint like the target's. The default reference
prefers declared triggers and sync-named channels; reopening after Apply offers the next unaligned
target. Apply ignores the second press of a double-click, which preserves D-242's single footer
slot. A manual preview that moves nothing is not applicable.

**Alternatives rejected.** Lowering `MIN_MATCH_RATE` (weakens the D-108 commensuration guard for
everyone); keeping Preview beside Apply (reverses D-242); a time-based Apply lockout (breaks
programmatic and quick deliberate clicks).

**Validation.** `test_core_sync_guards.py` now proves the minority gate inside the overlap (a
camera spanning 160 pulses that recorded 70) and that a partial-session camera is accepted;
`test_core_sync_precision_reason.py` covers every shortfall branch; `test_sync_review_fixes.py`
covers each dialog state above. Golden sync tests are untouched.

## 2026-10-16 · D-244 · Review fixes outside alignment: imports state their timebase, nothing writes or deletes on one click

**Context.** The same UI/UX review found the import wizard reading a modern seconds epoch as
milliseconds and taking `tail_x` for a clock, frame-step following the first camera, custom
painters drawing the dimmed selection colour, overlay "halos" that were never drawn, lanes and
links unreachable by keyboard, and two file hazards: a status-bar Delete All Cache one stray click
from closing the session (D-215), and Generate Proxy writing into the recording's folder unasked.

**Decision.**
- Import: numeric formats are guessed by magnitude decade, with an **Elapsed time** format; an
  epoch format fixes `time_unit`; a timezone is required only for clock text without an offset
  (the AGENTS trap, now enforced); the sentinel defaults to none; per-channel units are entered
  (`import_config["units"]`, only when typed, so cache keys are unchanged otherwise); a
  **Reads as** line states the parsed start, span, step and rate.
- Frame step follows the focused camera, else the nearest next frame of any camera.
- The status bar keeps the cache size beside a `⋯` of the File → Cache actions (D-215's button
  is withdrawn; the commands remain one authority). A proxy is saved where the user chooses
  (suggested beside the video, kind `proxy` remembers the folder) and offered for opening.
- Preferences show `Setting.choice_labels`; the font scale is 0.9/1.15/1.3/1.5. The one-option
  Live selector and the Sweep preference (D-057 removed Sweep) are hidden.
- Relink resolves siblings from the move the user located, flags renamed files, and carries
  trigger files, identity swaps and alignment records to the new paths.
- Not done: collapsing Open Files into one button (rejected by the user, D-181); clip export
  still starts at the keyframe at or before A, as documented.

**Validation.** `test_import_time_check.py`, `test_scrubbing.py` (nearest/chosen camera),
`test_theme_accent_inherit.py`, `test_overlay_label_halo.py`, `test_timeline_keys.py`,
`test_preference_choice_labels.py`, `test_relink_bulk.py`, `test_cache_menu.py`, `test_align.py`.

### D-243 / D-244 follow-through: boundary precision and import preview parity

Sampled-clock precision uses the same resolution comparison in the core and worker: a bounded
floating-point allowance of min(1 µs, 0.1% of the requirement), only for resolution, prevents
1 kHz epoch timestamps from failing the 1 ms boundary through subtraction noise. Coarser clocks
still fail and name their resolution; one or two visual pairs also name their lack of an
independent check when no other precision check already failed. Manual mode shows Coverage
instead of a blank evidence area and hides unused Fit details.

The import preview and CSV loader agree on zoned ISO instants, explicit epoch units, anchor dates
and midnight rollover. Autodetection selects the ISO parser for timestamps ending in `Z` or a UTC
offset; elapsed and epoch summaries honour the selected format. Invalid numeric dates are
reported without crashing the dialog. Regression tests exercise wizard → config → loader using
known absolute timestamps, and precision tests use actual sampled epoch clocks.


## 2026-10-16 · D-245 · Current prop TOML owns its projection and recording references

**Context.** A readable prop could be adopted yet disappear after reopening a recording because
its camera projection lived only in a separately rediscovered calibration. Quiet calibration
required two cameras, pane order renamed the wheel’s reference frames, and absolute sensor paths
broke when the recording moved. Save destinations followed newly arriving sources, and a pending
revision depended on a GUI completion callback to become a registered write.

**Decision.** The single current `*_prop.toml` record version is **3**, defined by `PROP_VERSION`.
It embeds immutable effective camera models (intrinsics, distortion, extrinsics and affine/TPS
image correction), source identities, and reference camera/raw placement time. It also retains all
existing geometry, observations and accepted motion parameters. Native file references are
explicitly relative to the TOML where possible; logical source ids and cross-drive references are
preserved. Raw videos/dense sensor samples remain external recordings. No old-format reader,
conversion, migration or automatic rewrite is added; versions 1/2 and future versions report a
per-file unsupported-format issue and remain untouched. This advances D-239’s current version.

Capture occurs before command construction. Accepted geometry displays, refits and checks through
its saved camera context, independently of live calibration and pane order. Edits and undo keep
that context. A first calibrated ladder step may carry the small before/after context in its
existing inverse step command; neighbouring steps are never copied into history. An uncalibrated
record may have an empty camera context, preserving 2D evidence without inventing a projection.
A wheel’s reference camera must be present to name its frame evidence. Missing sensor samples
leave motion unknown; the known placement pose remains drawable at its placement frame. The
inspector explains these dependencies; existing overlay actions remain the visibility authority.

Each prop keeps its accepted/adopted owner folder. Nested-camera discovery may adopt an ancestor’s
record only when saved camera source identities prove ownership. Explicit Retry rescans current
files after a per-file failure. Obsolete discovery source sets/session generations cannot update
the live store. Accepted writes enter a thread-safe coalescing queue drained by the registered
worker itself, including edits accepted during a write and ordinary shutdown. Recording discovery
waits for pending writes on its worker. Publication remains atomic and ownership checked; only a
completed latest revision in the current session announces success. The job manager’s bounded
shutdown still applies to stalled filesystems.

**Why.** A calibration filename is provenance, not enough information to reproduce a projection.
A saved source/reference identity is evidence; the first pane at reopening is not. Worker-owned
queues preserve accepted edits without keeping the GUI event loop alive during shutdown.

**Rejected.** Legacy migration (explicitly outside scope); embedding recordings in TOML; guessing
replacement sensors or reference cameras; drawing invented motion when readings are missing;
reusing cache storage for authored props; a second accepted prop store.


## 2026-10-16 · D-246 · A frame step keeps its chosen timestamp and picture clicks select the camera

**Context.** After the mixed-camera stepping change, Left/Right could reach their QAction and
transport signal yet leave the playhead unchanged: `step_frame` chose a camera’s adjacent frame,
then `seek(exact=True)` snapped it onto the first camera’s accepted trigger clock. At differing
rates that trigger could still be the current time. Pausing before choosing a step could also
change its starting frame. Normal picture clicks were not wired to camera selection and could
leave an editor holding the caret keys, even though the user had clicked back onto the footage.

**Decision.** `Player.seek` keeps exact decoder seeking separate from generic evidence snapping,
with keyword-only `snap_to_evidence=True` preserving normal scrub, seek and pause behavior.
A frame/sample step chooses its recorded target before pausing and seeks it with exact decoding
and `snap_to_evidence=False`. The selected camera’s frame timestamps, or the nearest next camera
frame when none is selected, remain the authority established in D-244. Never re-snap an already
chosen frame onto a different camera’s clock. MasterClock remains the only time state.

A picture or interactive overlay click moves focus to its VideoPane and emits `activated`;
VideoGrid forwards `pane_activated(path)` to the existing source-selection handler. Right-click
context menus retain the same selection. Editing controls/dialogs keep their existing key policy;
no shortcut bindings, frame timestamps or accepted mappings change.

**Validation.** Real generated videos reproduce the failed arrow dispatch through the main window,
then verify forward/backward movement after exact alignment, with a clicked camera and with no
selection, while paused and while playing. The clicked-camera cases begin with an editor holding
modified text. Existing generic exact-scrub and golden sync assertions remain unchanged.

## 2026-10-19 · D-247 · `tr()` looks strings up under the context `lupdate` writes

**Context.** `ui/i18n.tr()` called `QCoreApplication.translate("avialsync", text)`. PySide6 6.11's
`lupdate` extracts every bare `tr("...")` call under the empty context, so a catalogue built with
the command in `resources/i18n/README.md` loaded without complaint, matched nothing, and left the
interface English. Reproduced: one message translated and installed returned the English source for
context `"avialsync"` and the translation for `""`. The only test covered having no catalogue, and
`translatable_ratio` measures wrapping, not whether a wrapped string can ever be found.

**Decision.** `tr()` uses the empty context, the one the extraction tool writes for its call sites.
All 2,009 call sites stay as they are, and one shared context still means a word is translated once.
`test_a_catalogue_built_from_the_source_translates_the_menu` runs `lupdate` on the real Help menu
source, compiles one translated message with `lrelease`, installs it, and asserts the constructed
window's action reads the translation. A PySide6 upgrade that changes the extracted context fails
it.

**Alternatives rejected.** Rewriting the `.ts` context after extraction (a second step every
translator must remember, and one more place the context is named); calling
`QCoreApplication.translate("avialsync", ...)` at every site (2,009 edits, for no gain).

**Not changed.** Indirect keys (`tr(variable)`), f-strings outside known setters, plurals, the
language-independence of shortcut ids, and shipping catalogues were TRANSLATIONS_PLAN.md T2–T7,
parked on 2026-10-19 (`archive/plans/`).

## 2026-10-19 · D-248 · Code moved out of MainWindow may carry its private accesses into the baseline

**Context.** D-148 freezes every `window._*` access in controller modules and lets the baseline only
shrink. D-066 requires moved code to keep calling the window's own methods, because tests patch
instance attributes such as `window._run_job`. Moving a body out of `main_window.py` therefore makes
its existing private accesses visible to the boundary test for the first time; inside the window
they were `self._x` and uncounted. Under the zero-allowance rule, most of WINDOW_COMPOSITION_PLAN
Stage A could not move.

**Decision.** During the window composition, a slice that moves code verbatim out of `MainWindow`
may add that code's private accesses to `tests/controller_private_access_baseline.json`, in the
same commit, naming the slice. This is coupling made visible, not coupling added. A slice still
removes any duplicate handle it can (A3 dropped `_proxy_worker`/`_proxy_thread`, which JobManager
already owns), and new code that is not a move keeps the zero allowance. `main_window_lines` is
lowered in every slice.

**Alternatives rejected.** A narrow input object per slice (cleaner, roughly two to three times the
work and test churn per slice); moving only code that needs no private access (keeps the count
falling but leaves most of the file in place).

**Consequences.** The baseline's total rises during Stage A while `main_window.py` falls. Stage B
(proposed D-next-e) is where those accesses become public coordinator attributes and the baseline
shrinks again.

## 2026-11-23 · D-249 · Multi-monitor detachment, undoable camera reordering, and persisted 2D/3D view transforms

**Context.** Multi-camera behavioural and electrophysiology rigs routinely span two or three displays.
Only the plot stack could detach; individual cameras, the 3D tracking pane, the two-photon imaging
pane, and secondary inspector pages (`Values` or `Changes` alongside `Sources`) remained locked to
one window. Camera tile order followed load order with no way to rearrange views, per-camera zoom/pan
and 3D orbit/up-axis were lost on reopen, and `Open Files` consumed vertical inspector height even
after sources loaded.

**Decision.** `ui/panel_detachment.py` owns non-modal detachment for `View → Detach 3D View`,
`View → Detach Imaging`, per-camera `Detach this camera` / `Return camera to grid`, and
`View → Inspector → Pop Out Current Inspector Page` / `Pop Out Page`, with `View → Bring Panels Back`
re-docking and re-centring every detached surface cleanly. Camera order is mutated through
`ReorderVideosCommand` (`Alt`+drag on a camera tile or `Move Camera Left/Right` in the pane menu),
syncing `VideoGrid` and `SidebarPane` reversibly. Non-default per-camera `(zoom, pan_x, pan_y)` and
3D `(up_axis, up_inverted, azimuth, elevation, zoom, pan_x, pan_y)` persist in `.avv` sessions and
named workspaces, deferred across asynchronous media probing. `Open Files` carries a `Hide`/`Show`
disclosure toggle that re-expands automatically when sources are cleared (preserving D-181's open
default while assembling multi-source sessions), and `interface/toolbar_labels`
offers optional text beside toolbar glyphs while keeping glyph-only as default (D-174).

## 2026-11-23 · D-250 · Bidirectional `J`/`K`/`L` shuttle, draggable range annotations, and ethogram hotkeys

**Context.** Behavioural review workflows (BORIS, Bento, DaVinci Resolve) rely on reverse/pause/forward
`J`/`K`/`L` shuttle, direct dragging of annotation boundaries, `Mark A–B Range`, marker-to-marker
stepping, and single-key ethogram coding (`1`–`9`) without touching the mouse.

**Decision.** `PlaybackState.direction` (`±1`) and `MasterClock.set_direction` carry signed playback
direction while keeping `rate` strictly positive in `[0.01, 10.0]`. `J` shuttles in reverse (starting
at `-1×` and stepping rate up on repeated presses), `K` pauses unconditionally and resets direction
to `+1`, and `L` shuttles forward (`Shift+Left` / `Shift+Right` retain repeatable `±1 s` jumps).
`MoveMarkerCommand` (with `merge_with` coalescing) backs draggable point/range handles on both plot
rows and `TimelineOverview`. `Edit → Mark A–B Range` (`Shift+M`), `Previous / Next Marker`
(`Alt+Left` / `Alt+Right`), configurable `1`–`9` point/bout ethogram hotkeys (`ui/ethogram_bar.py`),
and kind/text filtering in `ChangesPanel` complete the behavioural annotation loop.

## 2026-11-23 · D-251 · Registered 2D pose confidence, trails, skeleton, loupe, epipolar curves, and suspect scan

**Context.** Raw 2D tracker dots give no indication of model likelihood, recent trajectory smoothness,
anatomical connectivity, sub-pixel placement target, multi-camera geometric consistency, or where in
an hour-long recording the tracker failed.

**Decision.** Five new layers are registered in `ui/overlay_registry.py` (rule 13, D-090):
`tracking.skeleton_2d`, `tracking.trails`, `tracking.confidence`, `tracking.epipolar`, and
`camera.loupe`, controlled by `overlays/confidence_threshold` and `overlays/trail_frames` in
`core/settings_schema.py`. `core/calibration.py::epipolar_curve` back-projects a pixel ray through
the source camera (undoing OpenCV distortion and any `ImageCorrection` TPS warp) and projects
positive-depth samples into sibling calibrated cameras during 3D marker placement and `Fix Tracker`
drags. `ui/pose_suspects.py` scans cached pose columns off-thread via `MainWindow._run_job` (rule 11)
for low-likelihood valleys and MAD-normalised velocity spikes, navigated via `Edit → Previous / Next
Suspect Frame` (`Ctrl+[` / `Ctrl+]`).

## 2026-11-23 · D-252 · Direct plot canvas zoom/pan, hover crosshairs, pinned rows, and Overlaid / Heatmap modes

**Context.** Inspecting 32–234 electrophysiology or calcium channels required leaving the plot canvas
for the time-span spinbox, switching to the `Values` tab to read amplitudes or `Δt`/`Δy` intervals,
losing sight of reference TTL/wheel rows while scrolling, and viewing dense ROI matrices only as tall
stacks of individual lines.

**Decision.** `ui/plot_canvas_nav.py` adds cursor-anchored `Ctrl`/`Cmd`+wheel time-span zoom and
middle-button / `Shift`+left-drag horizontal pan while leaving unmodified wheel scrolling to
`_plot_scroll`. `ui/plot_crosshair.py` renders a synchronized hover hairline across visible plot rows
(mirrored onto `TimelineOverview`), an O(1) inline value+unit pill on the hovered row, and on-canvas
shaded interval + `Δt` / `Hz` / `Δy` badges when both Measure A and B pins are active. Rows can be
pinned to a sticky top `PlotStackView` via the row context menu (`Pin {name} to top`) reusing their
existing `MappedChannelReader`, and `PlotHeader` switches between `Stacked`, `Overlaid` (paired with
dash patterns per rule 17), and `Heatmap` (a 2D Viridis carpet built strictly from `PlotPageWorker`'s
decimated pyramid envelopes, rule 4).

## 2026-11-23 · D-253 · Perceptual imaging LUTs, clipping highlights, live pixel readouts, and 2P ROI linking

**Context.** Single-hue additive channels conceal subtle ΔF/F gradients and offer no warning when
display windowing clips dark background or saturates bright somata; ROI mosaic tiles had no direct
link to their plotted fluorescence traces.

**Decision.** `core/imaging_display.py` adds perceptual lookup tables (`viridis`, `magma`, `inferno`,
`turbo`) alongside the additive channel colours while keeping NaN pixels black, plus undoable
`ImagingView.show_clipping` (`Clip` in `ImagingControls`) highlighting under-exposed (`<= low`)
pixels in cyan and saturated (`>= high`) pixels in red on the imaging reader thread (rule 16).
`ImagingPane` and `VideoSurface` report live `(x, y)` coordinates and raw float/RGB pixel intensities
on pointer hover without disk I/O. `ImagingMetadata.roi_boxes` (populated by `NWBRoiGridSource`)
drives `ui/roi_linking.py`: clicking an ROI tile reveals and scrolls to its trace in `PlotPane`, and
hovering an ROI row in `PlotPane` outlines the corresponding cell tile in `ImagingFrameView`.

## 2026-11-24 · D-254 · Unified signal grouping across Sources, Plots, and the Values inspector

**Context.** Multi-modal NWB, electrophysiology, IMU, and pose recordings exposed ungrouped or overly
nested channel walls: `channel_tree` missed hyphen/colon delimiters, split `tail_base_x` at the first
underscore, left mixed `CH`/`ADC` banks flat, and kept redundant NWB wrapper nodes (`RoiResponseSeries`,
`SpatialSeries`) expanded across hundreds of ROIs; `PlotPane` offered global `Overlaid`/`Heatmap`
modes that mixed incompatible physical units on one axis while clipping long dotted names in the 104 px
gutter; and `ReadoutPanel` (`Values`) dumped raw `[sample_index]` brackets and hidden channels in a flat
clipped list.

**Decision.** `ui/channel_tree.py::channel_tree_paths` derives shared hierarchy paths across `/`, `.`,
`_`, `-`, `:`, longest equal-count stems, multi-bank numbered hardware stems, and redundant NWB wrapper
elision, with `SensorInfoWidget` displaying `active/total` group badges and starting hidden or `> 16`-leaf
groups collapsed. `PlotHeader` and `PlotModeCanvas` (`ui/plot_group_canvas.py`) add `Grouped`
(`plot_view_mode = "grouped"`), partitioning visible channels by `(source_id, signal_group, unit)` into
independent X-linked bands (`<= 8` overlaid traces with legend, `> 8` per-group Viridis raster), while
`plot_row.py` renders concise `group · leaf` gutter labels. `PlotPane.visible_sources_changed` feeds
only visible channels to `ReadoutPanel` (`ui/readout_widgets.py`), which groups signals with collapsible
`μ [min…max]` summaries for dense (`> 6`-channel) groups and keeps raw sample indices strictly in the
copyable `Text view…` summary.

## 2026-11-26 · D-255 · 3D-to-2D reprojection skeleton overlay and drop-in `*_reprojected.csv` export

**Context.** Checking calibrated 3D pose reconstructions against raw 2D camera tracking lacked limb
connectivity on the 3D-to-2D reprojected points, could not toggle raw and reprojected markers/skeletons
independently without losing skeleton contrast when both were shown, and offered no way to export
calibrated 3D-to-2D reprojections back as per-camera 2D tracking CSVs that downstream analysis scripts
could consume without code changes.

**Decision.** `tracking.reprojection_skeleton` is registered in `ui/overlay_registry.py` (rule 13,
D-090) and synchronized live with `Tracking3DPane`'s active 3D skeleton edges. Body-part markers (raw
2D `●` dots and 3D reprojected `+` crosses) keep their shared 2D/3D pastel `POINT_COLORS` palette
(`ui/tracking_colors.py`). Skeleton limb lines render in crisp white (`SOLO_SKELETON_COLOR`) whenever
only one pose family (raw 2D or 3D reprojection) is visible on a camera; when both are active
simultaneously, the raw 2D skeleton stays solid white while the 3D reprojection skeleton switches to a
CVD-validated pastel sky blue (`DUAL_REPROJECTION_SKELETON_COLOR`, dashed, rule 17). `File → Export
Changes…` and the `Exports` inspector tab (`ChangesExportWorker` + `ReprojectedPoseJob` +
`core/reprojected_pose_export.py`) offer one `<Stem>_reprojected.csv` per calibrated camera beside its
data, cloning existing 2D DLC/Lightning Pose headers, `scorer`, `likelihood`, smoother columns, and
2D-only landmarks verbatim while replacing matched `(point, x)`/`(point, y)` cells with depth-gated
camera projections (and recording provenance in the companion `.json` sidecar). `Edit → Pick
Reprojection Markers…` (`ui/reprojection_markers_dialog.py`, also reachable inside `Export Changes…`)
writes undoable, session-persisted per-camera marker subsets into the single headless authority
`core/reprojection_selection.py::ReprojectionSelectionStore` (`SetReprojectionMarkersCommand`); both
`calibration_controller.reprojected` (live camera overlays and skeletons) and `ui/reprojected_pose_export`
(export eligibility, row summaries, and worker snapshots) read from that store so unselected markers stay
hidden on the camera's reprojection overlay and keep their original 2D values untouched in exported CSVs,
with zero discrepancy between display and export. `is_own_sidecar` excludes `*_reprojected.csv` from
folder re-import scans.

## 2026-11-30 · D-256 · Frame-matched 3D/2D physical-prop tracking CSV export, feature picker, and derived channels

**Context.** Physical props (`Wheel`, `Ladder`, `BeltProp`, `BallProp`) evaluated 3D geometry and projected
overlays only transiently for the current frame on screen: users could not export frame-by-frame 3D prop
landmark trajectories or per-camera 2D prop projections as tracking CSVs, restrict exports to a subset of
bars/rungs/marks, inspect or plot derived prop kinematics (`turn_deg`, `angular_velocity_deg_s`,
`rim_speed`, `travel`, `speed`, `quat_w/qx/qy/qz`, `angular_speed_deg_s`), or open exported prop CSVs back
in AvialSync aligned 1-to-1 with existing camera videos and pose trackers.

**Decision.** `core/prop_tracking_selection.py` (`PropTrackingSelectionStore`, `prop_features_for`,
`derived_specs_for_prop`) is the single headless authority for per-prop landmark subsets, 3D/2D output
targets, and optional derived kinematic channels, mutated via `SetPropTrackingSelectionCommand` and saved
in `SessionState.prop_tracking`. `Edit → Pick Prop Tracking Features…` (`ui/prop_tracking_dialog.py`, also
reachable inline inside `Export Changes…`) configures those subsets, offers `Clicked Reference Only`
filtering and one-click live plotting (`DerivedPropChannelsWorker` → `PlotPane`), and updates
`ExportChangesDialog` immediately with zero discrepancy. `core/prop_tracking_eval.py`,
`core/prop_tracking_export.py`, and `engine/prop_tracking_job.py` evaluate all four prop kinds off the UI
thread on the exact session 3D pose or per-camera presentation-time frame grid (linearly interpolating
scalar bindings without bridging gaps, SLERPing ball quaternions, and encoding wheel camera-facing bar
visibility in 2D `likelihood`), publishing `<Prop>_prop_3d.csv` (`fnum`, `<feature>_x/_y/_z`, optional
derived channels, `time_s`) and `<Camera>_<Prop>_prop_2d.csv` (DeepLabCut 3-row header) with `.json`
provenance sidecars (`prop-tracking-3d`, `prop-tracking-2d`). `AOLEksLoader` claims `*_prop_3d.csv` at
`0.95`, preserves exact exported `time_s` master timestamps, and imports recognized derived kinematic
columns alongside XYZ triplets (`BatchImportDialog` defaults `*_prop_3d.csv` to `3D pose`);
`TrackingLoader` claims `*_prop_2d.csv` at `1.0` and `calibrate_overlay_timing` locks it to its camera's
exact presentation times; `DropScanWorker` skips both suffixes during directory scans while leaving
direct file opens/drops active in `LoaderRegistry`.

## 2026-12-02 · D-257 · Inspector `Log`/`Edits` naming, shared accent checkmarks, unified Measure↔A–B pins, annotation grid export, and stimulus TTL blinker overlay

**Context.** Ten day-to-day review rough edges surfaced together: (1) inspector `Messages` and `Changes`
read ambiguously against acquisition logs and user-authored edits; (2) hiding or removing every plotted
channel and restoring one left `PlotStackView`'s internal `QGraphicsGridLayout` compressed in a corner
until a manual window resize; (3) Qt platform styles drew menu and checkbox ticks in low-contrast dark
or white ink instead of the active accent colour; (4) plot `Set Measure A/B` and transport `A–B` loop
markers kept separate state, while reverse-order (`t+` then `t-`) range/bout clicks were not normalized
everywhere; (5) several toolbar, menu, plot, and transport controls lacked descriptive tooltips (and
`Flag Frame` did not surface `Edits`'s `1`–`9` behaviour keys); (6) annotated flags/bouts had no visual
comparison grid or aligned frame-snapshot export analogous to `Export Stimulus Grid…`; and (7) papers
presenting optogenetic or sensory trials need an on-video stimulus blinker dot matched to the plotted
TTL channel's colour that turns on as TTL rises, stays lit while high, turns off when TTL falls, and
appears identically in snapshots and grid exports.

**Decision.**
- **Inspector naming:** the acquisition message page is named `Log` and the user-edits page is named
  `Edits` across `InspectorNav`, panel headers, `Data Streams`, `View → Inspector`, `Preferences`, and
  event-source labels, while the top-level menu bar keeps `Edit` so the two are never conflated; stored
  QSettings keys (`"messages"`, `"changes"`) stay stable so existing user preferences survive.
- **Plot relayout:** `PlotPane._relayout_rows` activates `ci.layout` and resizes `graphics_layout` /
  `_pinned_layout` to the live `_plot_scroll.viewport()` width before `_link_x_axes`, which skips hidden
  (`visible=False`) rows when picking `_master_plot`.
- **Shared accent checkmarks:** `ui/tick_style.py` installs a palette-aware `QProxyStyle` over the active
  application style (`load_saved_theme`), painting crisp checkmarks in `system_accent` — the same accent
  role `ScrubBar` uses — across menus (`CE_MenuItem`), checkboxes (`PE_IndicatorCheckBox`), and item-view
  check indicators (`PE_IndicatorItemViewItemCheck`) without application-level QSS.
- **Unified Measure ↔ A–B & linear past-to-future spans:** `PlotInteractionController` draws Measure A/B
  across every visible stacked row and `Grouped` / `Overlaid` / `Heatmap` band, syncs bidirectionally
  with `Transport` A–B loop pins (including `Clear Loop`), and normalizes `min(t0, t1) .. max(t0, t1)` across
  measure pins, `A–B` loop points, `1`–`9` ethogram bouts, `AnnotationStore.add_range` / `set_span`, and
  `marker_rows()`.
- **Annotation grid & frame PNG export:** `File → Export Annotation Grid…` (mirrored in `Edits` and
  `Exports`, `ui/annotation_grid_export.py`) opens `StimulusGridDialog` pre-focused on annotations and
  per-label event groups, adding an `Aligned frame images (.png)` mode (`AnnotatedFramesExportWorker`,
  published via `_save_png`) alongside `.mp4` comparison grids and per-event trimmed clips.
- **Registered stimulus TTL blinker (`camera.stimulus_blinker`):** registered in `ui/overlay_registry.py`
  (rule 13, D-090) with undoable channel selection in `ui/stimulus_blinker.py::StimulusBlinkerStore`
  (`SetStimulusBlinkersCommand`, persisted in `SessionState.stimulus_blinkers`, configurable threshold
  and active-low inversion in `core/settings_schema.py` cached via `settings_revision()`). One shared
  painter (`engine/blinker_render.py::draw_blinker_circles`) renders each active channel's exact
  `trace_color` circle in the top-left corner below the camera name on live `VideoPane`s (`PaintCanvas`,
  tracked at master time via `Player._update_timeline_views`), in `Export Snapshot` (`capture_video_tile`
  and `_grid_cells`), and on camera tiles in `Export Stimulus Grid…` and `Export Annotation Grid…`.


## 2026-12-02 · D-258 · Unified `Clock drift` wording, leftmost `Grid View` and `Pan` video toolbar controls (`Ctrl`+drag), and automatic + `Align`-menu camera frame timing alignment

**Context.** Four day-to-day camera and timing friction points needed addressing together:
1. Per-source timing controls mixed `Drift:` row labels with `clock gains` tooltip copy (`ui/sidebar.py`, `ui/imaging_card.py`, `ui/sync_form.py`, `core/drift.py`), obscuring that all channels/cameras share one concept: **clock drift** (`ms/h`).
2. Magnified video views only panned via middle-mouse drag, which is awkward on trackpads or two-button mice and had no discoverable button in the video tools row (`ViewToolbar`) nor a `Ctrl`+left-drag gesture (including while `Fix Tracker` or `Add 3D Marker` is active).
3. Opening or dropping an individual camera video ignored associated text/CSV camera frame-timing files unless a full session scanner (`AOLSessionSource`, `OpenEphysSessionSource`) pre-populated `config["frame_timestamps"]`, gave no explicit `Align`-menu command to inspect, attach, or revert a camera's frame-timing file, and did not show in the card or properties panel whether external frame timings or container timestamps were in use.
4. `Grid view` lived as a lone checkbox inside the sidebar `Videos` header instead of starting the lower video tools bar (`ViewToolbar`) ahead of `Flag Frame`.

**Decision.**
- **Unified `Clock drift` terminology:** `SensorInfoWidget`, `VideoInfoWidget`, `ImagingInfoWidget`, `TimingDisclosure`, `DriftSpinBox`, `SyncWizard`, `core/drift.py`, and user documentation use `Clock drift:` (`WrapLongRows` on timing `QFormLayout`s so narrow sidebars never clip labels) and `clock drift` throughout, retiring `clock gain(s)`.
- **Leftmost `Grid View` + `Pan` tool + `Ctrl`+left-drag:** `ViewToolbar` (`ui/view_toolbar.py`, `ui/menus/view.py`) places `Grid View` (`_act_grid_view`, `"grid"` glyph) at the leftmost slot before `Flag Frame`, retiring the sidebar `Videos` checkbox, and adds a checkable `Pan Videos` (`_act_pan_videos`, `"pan"` glyph) button beside `Flag Frame` / `Fix Tracker`, mutually exclusive with `Fix Tracker` and `Add 3D Marker`. `VideoSurface` (`ui/video_pane.py`), `PointEditMixin` (`ui/point_edit_tool.py`), and `VideoGrid` (`ui/video_grid.py`) pan magnified views via middle-drag, `Ctrl`+left-drag (even while `Fix Tracker` or `Add 3D Marker` is active, without triggering grid tile-reorder drags), or plain left-drag when `Pan Videos` is toggled on.
- **Automatic & `Align`-menu camera frame timing alignment (`loaders/camera_timing.py`, `ui/camera_timing_dialog.py`, `ui/camera_timing_apply.py`):**
  - `loaders/camera_timing.py` parses AOL `*-relative times.txt`, 2-column frame-number + timestamp `.txt`/`.csv`/`.tsv` files (`s`, `ms`, `us`, `ns`, or header-declared units, including sparse indexed frame numbers and hardware exposure-drop counts), and opt-in 1-column per-frame timestamp files while strictly rejecting DeepLabCut/pose CSVs (`_POSE_HEADER_TOKENS` + integer counter checks).
  - `VideoOpenWorker` (when `"frame_timestamps"` is absent from `config`) and `DropScanWorker` automatically discover associated camera timing files beside opened/dropped videos while keeping `VideoStandardLoader.open(path, {})` sidecar-free unless configured, and `session_controller.py` / `video_controller.py` persist and relink `VideoEntry.metadata["frame_timestamps"]` across `.avv` sessions (setting `""` when the user explicitly opts for container timestamps so reopen respects that choice).
  - `Align → Align Camera Frame Timings…` (`CameraTimingDialog`) probes timing files off the UI thread via `MainWindow._run_job`, previews aligned frame counts, frame-number span, dropped exposures, and measured rate, and applies or reverts exact frame mappings undoably through `AcceptSyncCommand` (`sync_camera_timing_from_evidence`), while source cards (`Frame timing file · <name>`) and `VideoPropertiesPanel` (`Frame timing`) report the active timing authority.


## 2026-12-03 · D-259 · Live-captured Demo Mode workspace guide popup (`DemoSplashDialog`)

**Context.** Users launching `avialsync demo` (or clicking `Try the demo session` on the empty drop screen) land directly in a dense multi-pane workspace (four CFR/VFR cameras, 3D pose view, video/mark tools, aligned Y-axis channel scales, pyramid trace stack, time-span/mode strip, `Data Streams`, and master timeline scrubber) with no visual orientation showing what each region is, no explicit badge indicating that the session is running in Demo Mode on synthetic files, and no immediate one-click link to the Read the Docs user guide. A bundled static screenshot PNG would bloat the wheel/installers and drift out of date whenever workspace chrome, themes, or DPI scaling change.

**Decision.**
- **Demo-only non-modal popup (`demo.py`, `__main__.py`, `ui/demo_splash.py`):** `DemoLaunch` waits non-blockingly (`QTimer` readiness poll bounded by `perf_counter`, bypassed when `--smoke-test` is active) until all four demo cameras have decoded an initial frame and `PlotPane` has installed its initial pyramid page, then captures `window.grab()` alongside live widget bounds (`ui/demo_splash_layout.py::capture_demo_regions`) and opens a non-modal `DemoSplashDialog` (rule 11, D-091), torn down automatically on `DemoLaunch.shutdown()` or `Reset Session`. Normal launches (`avialsync`, `avialsync open …`, file drops) never invoke `DemoLaunch` and never show the popup.
- **Collision-free callout ring & spotlight canvas (`ui/demo_splash_layout.py`, `ui/demo_splash_canvas.py`):** nine workspace regions (`Side Menu (Inspector)`, `Video Panes`, `3D Pose View`, `Marks & Video Tools`, `Plotting Area`, `Channel Scales`, `Time Span & Modes`, `Data Streams & Marks`, and `Timeline Scrubber`) are normalized to `[0, 1]` window fractions (splitting `PlotPane` cleanly at `_GUTTER_WIDTH_PX` so Y-axis scales and trace curves never overlap). `plan_demo_canvas` packs callout cards around all four sides of the aspect-fitted screenshot in monotonic anchor order so cubic Bezier leader arrows never cross; hovering a card/box or pressing `←`/`→` spotlights that region.
- **Palette-live Demo Mode badge & Read the Docs link:** `DemoModeBadge` and `DemoAnnotatedCanvas` paint exclusively from `QPalette` + `ui/theme.py` (`system_accent`, `accent_hue`, `marker_color` CVD-safe Okabe-Ito palette paired with numbered `1`–`9` badges, `surface_color`, `separator_color`) with zero QSS (D-094, D-106), and `Click here for Documentation (Read the Docs)` opens `project_urls()["Documentation"]` (`ui/about.py` single URL authority) beside the primary `Explore Demo` button (`ControlRole.PRIMARY`, D-168).


## 2026-12-07 · D-260 · Reduced precision magnifier loupe magnification from 5× to 3×

**Context.** During manual point placement and `Fix Tracker` dragging (`camera.loupe` in `ui/pose_overlay_extras.py`), the `136 × 136` px corner magnifier inset used `_LOUPE_ZOOM = 5.0` (`~27 × 27` source video pixels). In practice, `5×` zoomed in too tightly around the cursor, cropping out neighbouring anatomical features and apparatus landmarks needed to judge where the target keypoint sits.

**Decision.**
- Reduce `_LOUPE_ZOOM` to 60 % of the previous magnification — **`3.0` (`3×`)** — while keeping `_LOUPE_SIZE = 136`, nearest-neighbor pixel rendering (`SmoothPixmapTransform = False`), automatic opposite-corner placement clear of `VideoPane.chrome_rects()`, and the sub-pixel cyan crosshair unchanged. At `3×`, the inset spans `~45 × 45` source video pixels, preserving crisp pixel-level targeting while keeping surrounding landmarks inside the inset.


## 2026-12-07 · D-261 · Permanent unsigned desktop installer distribution (no App Store / Microsoft Store signing)

**Context.** AvialSync distributes standalone desktop installers (`AvialSync-Setup.exe`, `AvialSync.dmg`, `AvialSync.AppImage`) directly via GitHub Releases alongside `pip install avialsync`. Earlier documentation referred to installers as *"not yet code-signed"*, implying commercial Apple Developer / Microsoft Authenticode signing or App Store / Microsoft Store distribution was pending. In practice, AvialSync will not publish signed builds through the Apple App Store or Microsoft Store; users approve the one-time OS security prompt on first launch (**System Settings → Privacy & Security → Open Anyway** or `xattr -dr com.apple.quarantine` on macOS, **More info → Run anyway** on Windows SmartScreen, `chmod +x` on Linux).

**Decision.**
- **Unsigned direct distribution is permanent, never a release bottleneck:** Official releases require zero Apple or Windows signing secrets in CI. Optional certificate hooks in `.github/workflows/release.yml` stay gated behind job-level `HAS_*` secret-presence flags (Phase 5 fork compatibility) and skip cleanly by default.
- **Guaranteed uniform ad-hoc Mach-O sealing on macOS (`packaging/macos/sign_notarize.sh`):** `adhoc_sign_app` re-signs all nested `.dylib`, `.so`, extensionless Mach-O binaries, frameworks, and `Contents/MacOS` executables bottom-up with `-`, verifies with `codesign --verify --deep --strict`, and fails the build if any Mach-O binary retains a vendor `TeamIdentifier`, ensuring macOS launches the app cleanly immediately after the user grants the one-time Gatekeeper approval.
- **No "not yet code-signed" prose:** User and developer documentation (`README.md`, `docs/install.md`, `docs/troubleshooting.md`, `docs/technical/development.md`) state directly that installers are unsigned open-source builds and give exact step-by-step first-launch approval instructions.


## 2026-12-26 · D-262 · Physical-prop geometric/lens accuracy, kinematic/sync fidelity, persistence hygiene, round-trip unit preservation, and UX hardening

**Context.** An end-to-end audit of all four physical-prop kinds (`Wheel`, `Ladder`, `BeltProp`, and `BallProp`) across `core/`, `engine/`, `loaders/`, and `ui/` surfaced several geometric, numerical, timing, persistence, round-trip CSV, and click-mode interaction gaps:
1. **Lens distortion & 3D geometry:** `PlaneView` fitted raw distorted-pixel homographies even when a calibrated `CameraModel` (with radial/tangential distortion or `ImageCorrection`) was loaded; 3D oblique ladder `_Lattice.spacing` projected onto `_pitch` alone instead of solving jointly in `[_across, _pitch]`; `WheelSpec`/`WheelGeometry` lacked `__post_init__` invariants (`bar_count = 0` could `ZeroDivisionError`), `wheel_fit` lacked cheirality and positive radius/half-width bounds, and `fit_labelled` dropped `dropped_third` on imperfect fallbacks; `fit_periodic_rotary` wrapped residuals discontinuously at `±P/2`, selected multi-start seeds by non-robust L2 sum-of-squares, and accepted narrow-sector non-monotonic harmonic fits; `rollers_from_corners` lacked a collinearity guard, thin `BeltRollers` lacked midplane top-vs-bottom `AMBIGUOUS_CROSSING` detection, `fit_ball_motion` accepted rank-deficient single-axis check sets, and passive world-to-body (`q⁻¹`) IMU streams had no `BallBinding.invert_quaternion` toggle.
2. **Kinematics, VFR timing & gap/dropout parity:** Sparse visual belt/ball keyframes produced all-`NaN` derived speeds because intermediate frames were uninterpolated; `finite_gradient` and `quaternion_angular_speed` weighted VFR steps equally (`0.5`) instead of 2nd-order Lagrange weights and used precision-losing `arccos(dot)`; `enforce_quaternion_hemisphere` failed to bridge across `NaN` dropouts; Wheel `rim_speed` forgot `1.0 / wheel.world_per_unit` when `WheelSpec.units` differed from calibration world units; `project_prop_to_camera` lacked 1-camera 2D `Ladder` projection, back-hemisphere `BallProp` occlusion (`likelihood = 0.0`), and radial-distortion fold-over masking; `MappedChannelReader` and `PropTrackingJob` diverged on `NaN` dropouts and `5e-7 s` post-gap boundaries; quaternion sampling did not verify cross-channel timestamps; and `_resolve_reference_frames` held visual props across inter-trial `FrameGaps`.
3. **Persistence, Undo/Redo, round-trip CSVs & placement UX:** `PropFileReadWorker` discarded `removed = true` tombstones (resurrecting ancestor `pose-3d/` props) and `PropStore.load` lacked case-insensitive deduplication; `PropTrackingSelectionStore` mutations on prop/camera removal bypassed the command bus; `_write_prop_provenance` omitted `"linear_unit"` and `"artifact_kind"`, causing `AOLEksLoader` to relabel `"cm"`, `"m"`, and unitless `""` exports as `"mm"`, while re-imported `*_prop_3d.csv` could hijack `pose_3d_clock` and out-of-range `template_2d` rows broke `*_prop_2d.csv` overlay timing on re-import; and in `ui/`, video-only sessions did not auto-load `pose-3d/calibration.toml` on entering Props, `PropContext` stayed stale when opening a 3rd camera or updating calibration, motion calibration mixed live reference readings with stale check readings after `TimeMap` edits, competing click tools (`Pan Videos`, `Add 3D Marker`, `Fix Tracker`, `PropsApp` sub-modes) could conflict, 3D prop/wheel visibility ignored `View → Overlays`, and placement lacked `Escape` cancel, step click undo, and epipolar guide curves.

**Decision.**
- **Lens-aware `PlaneView` & hardened core geometry (`core/calibration.py`, `plane_view.py`, `ladder_support.py`, `belt_rollers.py`, `wheel.py`, `wheel_fit.py`, `wheel_fit_labelled.py`, `rotary_calibration.py`, `visual_prop_tracking.py`, `prop_motion_calibration.py`):**
  - `CameraModel.project_normalised` and `valid_distortion_mask` detect radial turnaround roots and non-positive distortion Jacobians; `PlaneView(..., camera=...)`, `lay_out_rungs(..., camera_model=...)`, and `BeltSideView.plane_view(camera_model)` fit homographies in undistorted normalized pinhole coordinates whenever a `CameraModel` is available.
  - 3D `_Lattice.spacing` solves `[u, t]` via the 2×2 `[_across, _pitch]` Gram system; `LadderPoint.resolved` rejects extreme (`> 50 px`) stereo mismatches (mapped to `INCONSISTENT_VIEWS` in visual tracking); `WheelSpec` and `WheelGeometry` enforce `__post_init__` invariants and orthonormal `basis()`; `wheel_fit` enforces cheirality, precomputed camera/slot matrices, and sign-canonicalized `zero`/`axle` axes, and `fit_labelled` preserves `dropped_third` across all fallback paths.
  - `fit_periodic_rotary` uses a two-stage analytic `C^∞` circular chord + branch-locked linear `soft_l1` solve, selects multi-start winners by cancellation-free `soft_l1` cost, and rejects ill-conditioned or non-monotonic harmonic transfers.
  - `rollers_from_corners` rejects collinear corner clicks; `_belt_visual` flags `AMBIGUOUS_CROSSING` near the midplane of `BeltRollers`; `fit_ball_motion` enforces singular-value conditioning (`rcond = 1e-3`); and `BallBinding(..., invert_quaternion: bool = False)` (`BallBinding.visual_rotation`, persisted in `[ball.binding]` when `True` under `PROP_VERSION = 3`) supports passive world-to-body quaternion streams everywhere.
- **Exact kinematics, units, occlusion & sensor-sampling parity (`core/prop_feature_catalog.py`, `prop_tracking_selection.py`, `prop_tracking_kinematics.py`, `prop_tracking_eval.py`, `channel_reader.py`, `engine/prop_tracking_sampling.py`, `prop_tracking_job.py`):**
  - Sparse visual belt travel (linear) and visual ball orientation (SLERP) interpolate across intermediate frames between consecutive solved keyframes (breaking across `FrameGaps` while keeping 3D landmarks strictly on observed frames per D-149); `finite_gradient` and `quaternion_angular_speed` use 2nd-order non-uniform Lagrange weights and precision-safe `4 * atan2`; `enforce_quaternion_hemisphere` tracks the last finite quaternion across `NaN` gaps.
  - Wheel `rim_speed` divides `geometry.radius` by `wheel.world_per_unit` to match declared `WheelSpec.units/s`; `project_prop_to_camera` projects 1-camera 2D `Ladder` features via `ladder_2d_feature_pixels`, sets `likelihood = 0.0` for back-hemisphere `BallProp` surface marks, and masks radial-distortion fold-over points to `NaN`; derived channel prefixes omit spurious `_pt` suffixes (`"Wheel X"` → `"wheel_x_turn_deg"`) and disambiguate slug collisions via `disambiguated_derived_prefix`.
  - `MappedChannelReader` and `PropTrackingJob` share identical `5e-7 s` UTC post-gap ULP knot snapping and `NaN`-dropout / `NaN`-successor semantics, `_sample_quaternion_series` verifies matching timestamps across all four quaternion channels, and `_resolve_reference_frames` respects `FrameGaps`.
- **Persistence, Undo/Redo, round-trip CSVs & Props UX (`core/commands.py`, `prop_file.py`, `prop_tracking_export.py`, `engine/prop_file_worker.py`, `loaders/aol_eks_loader.py`, `ui/`):**
  - `PropFileReadWorker` reads `read_prop_records`, honoring case-folded `removed = true` tombstones against ancestor resurrection and preserving non-shadowed ancestor `PropFileIssue`s; `PropStore.load` deduplicates case-insensitively and `_safe_name` blocks `0x7F`, Unicode control/format characters, `CONIN$`/`CONOUT$`, and `> 255`-byte filenames.
  - `SetWheelCommand`, `SetPhysicalPropCommand`, and `RemoveSourceCommand` carry optional `before_prop_selection` / `after_prop_selection` snapshots so `PropTrackingSelectionStore` and live derived channels undo/redo cleanly.
  - `_write_prop_provenance` records `"artifact_kind"` and `"linear_unit"` (including `""`), `AOLEksLoader` preserves `"cm"`, `"m"`, and unitless `""` channels without relabelling `""` to `"mm"`, `is_prop_tracking_3d_csv` prevents re-imported 3D prop CSVs from hijacking `pose_3d_clock`, `prop_has_3d_geometry` hides invalid 3D export targets for 1-camera props while enabling 1-camera 2D ladder exports, and `_resolve_grid` trims out-of-range `template_2d` rows.
  - Props UI loads/acquires calibration on video-only sessions, merges live calibrated cameras for newly opened/updated views, re-samples motion calibration checks through live `TimeMap`s, enforces mutual exclusion across all video click modes with `Escape` cancel, step click undo, and epipolar guides, honors `View → Overlays` in 3D, and surfaces `Pick Prop Tracking Features…` directly in Props.


## 2026-12-27 · D-263 · Plugin API v2 `VideoAnalyzerPlugin`, sequential PyAV frame streaming, `_avialroi.toml` arena/well/exclusion ROIs, and dynamic plugin overlays

**Context.** Labs routinely record single- or multi-camera behavioral footage without pre-computed neural-network pose files and need zero-GPU classical tracking, operant ROI detection, or custom lab video analyzers that run on background workers, stream native 8/10/12/14/16-bit PyAV frames without thrashing the interactive scrub cache, respect user-drawn arena/multi-well/exclusion ROIs, emit standard DLC 2D / 3D / time-series CSV artifacts directly into AvialSync's timing and editing pipeline (`Fix Tracker`, `Fix Identities…`, `Suspect Frames`), draw registered toggleable overlays (`D-090`), and propose prop motion evidence for explicit user acceptance (`Rule 8`).

**Decision.**
- **Sequential native-depth PyAV streaming (`engine/display_pipeline.py::extract_native_greyscale`, `engine/pyav_reader.py::PyAVReader.iter_frames`):** seeks once to the covering keyframe and decodes sequentially without polluting `PyAVReader._cache`, preserving `uint16` dynamic range on 10/12/14/16-bit greyscale footage (`D-093`) or yielding C-contiguous `uint8` luma/RGB arrays.
- **Headless `VideoAnalyzerPlugin` contract (`core/analyzer_api.py`, `core/registry.py`, `engine/analyzer_worker.py`, `ui/analyzer_host.py`, `ui/analyzer_dialog.py`):** discovered via `_BUILTIN_ANALYZERS`, `avialsync.analyzers` entry points, and `~/.avialsync/plugins/` drop-ins, listed in `File → Plugins` and `avialsync plugin-check`, and invoked from non-modal **`Edit → Run Video Tracker / Analyzer…`** via `MainWindow._run_job` (`Rule 11`). Returned `GeneratedTrackArtifact` files (`classical-tracking-2d`, `classical-tracking-3d`, `optical-events` via `core/classical_csv_writer.py`) auto-import undoably onto their target camera (`calibrate_overlay_timing`, `D-214`), 3D view, or `PlotPane`, while `PropMotionProposal` items open a non-modal review dialog (`Rule 8`) requiring explicit **`Apply Proposal`** before mutating any prop.
- **Interactive 2D ROIs, multi-well grids & exclusion masks (`core/rois.py`, `ui/roi_tool.py`, `ui/roi_dialog.py`):** supports `RectROI`, `CircleROI`, `PolygonROI`, and `WellGridROI` (`PlaneView`-mapped `rows × cols` well plates) across `"arena"`, `"zone"`, `"operant"`, and `"exclusion"` roles, vectorized pure-NumPy rasterization (`rasterize_roi`, `combined_arena_mask`), undoable `SetCameraROIsCommand`, atomic `<video>_avialroi.toml` sidecars (`D-160`, `D-197`), `.avv` `SessionState.rois` persistence, and **`Edit → Arena ROIs & Masks…`** click placement under registered overlay `"tracking.rois"`.
- **Dynamic plugin overlay registry (`ui/overlay_registry.py`, `ui/plugin_overlay_painter.py`):** `register_plugin_layers` and `rebuild_overlays_menu` register `OverlayLayerSpec` entries into **View → Overlays** and per-camera context menus, rendering `PluginFrameOverlay` (`OverlayEllipse`, `OverlayPolyline`, `OverlayVector`) in CVD-validated Okabe-Ito colours paired with dash styles and geometric glyphs (`Rule 17`, `D-094`).


## 2026-12-27 · D-264 · `ArenaProp` behavioral apparatus geometries, encoder-free optical prop kinematics, visual operant synthetic TTLs, and animal-to-prop interaction traces

**Context.** Beyond wheels, ladders, belts, and balls, behavioral rigs use standardized arenas and mazes (`open_field_box`, `circular_arena`, `y_maze`, `t_maze`, `plus_maze`, `radial_arm`, `barnes`, `water_maze`, `beam`, `rotarod`, `zone_object`, `pendulum`), often film wheels/belts/speckled balls or operant LEDs/levers/lickspouts without hardware encoders or wired TTL lines, and need purely geometric animal-to-prop distance, bearing, head-gaze, zone-occupancy, and ladder/beam foot-slip channels derived from existing 2D/3D pose tracks and placed props.

**Decision.**
- **Parametric `ArenaProp` (`core/arena_props.py`, `core/arena_prop_io.py`, `ui/arena_prop_controls.py`):** fifth physical-prop kind (`kind = "arena"`, `PROP_VERSION = 3` in `pose-3d/<name>_prop.toml`), supporting both calibrated `>= 2`-camera 3D plane placement and 1-camera lens-undistorted `PlaneView` metric placement, automatic behavioral `ArenaZone` derivation (center/border/corners, hub/arms, cyclic Barnes holes, water-maze platform, beam deck), solid-anchor / dashed-zone 2D (`wireframe_2d`) and 3D (`wireframe_3d`) rendering under `"tracking.props"`, and `rotarod` derived RPM / surface-speed channels in `Pick Prop Tracking Features…`.
- **Encoder-free optical prop kinematics (`core/optical_prop_kinematics.py`, `engine/optical_prop_worker.py`, `ui/optical_prop_controls.py`):** FicTrac-style 3-DOF speckled-sphere `SO(3)` rotation (`track_optical_ball`), metric rectified belt phase-correlation + space-time kymograph structure-tensor speed & lap seam detection (`track_optical_belt`), and `N`-th spatial Fourier spoke-ring wheel tracking (`track_optical_wheel`), all running off-thread via `_run_job` and presenting non-mutating `Rule 8` proposals for user review/apply.
- **Visual operant hardware → synthetic TTLs (`core/visual_operant_detectors.py`) & animal-to-prop interactions (`core/prop_animal_interactions.py`):** Schmitt-trigger/Otsu ROI luminance & opponent-chroma LED/beam detection, dual-template lever/door state correlation, and 4–14 Hz lickspout rhythm detection emit trigger-tagged time-series CSVs directly usable in `Align` and `Stimulus Blinker`; `compute_prop_animal_interactions` computes vectorized bodypart-to-prop distances, egocentric bearings, head-gaze ray angles, hysteresis zone-occupancy traces/bouts, and ladder rung-slip / balance-beam foot-fault events cross-referenced against `LadderStep.irregular`.


## 2026-12-27 · D-265 · Built-in zero-AI `Classical Particle & Arena Tracker` (`analyzers/particle_tracker`), Kalman/IMM/Particle-Filter engine, and wired-animal de-cabling

**Context.** Many behavioral paradigms (open-field/maze rodents, tethered electrophysiology/miniscope rodents with thick swinging cables, walking or tethered WBA *Drosophila*, and 96-well larval zebrafish) achieve deterministic, explainable, real-time CPU tracking without deep-learning weights or GPUs—provided classical segmentation handles freezing animals, low-contrast albino fur, water-maze glints, multi-animal crossings, and ephys/fiber-optic tethers rigorously.

**Decision.**
- **Built-in `ClassicalParticleTrackerPlugin` (`src/avialsync/analyzers/particle_tracker/`, zero OpenCV `D-075`, zero new dependencies):** implements `VideoAnalyzerPlugin` on pure `numpy` + `scipy` + `PyAVReader.iter_frames`, registered in `core/registry.py::_BUILTIN_ANALYZERS` and `[project.entry-points."avialsync.analyzers"]` so it ships out-of-the-box in `pip install avialsync` wheels and standalone `.exe`/`.dmg`/`.AppImage` desktop installers, paired with a standalone `src/`-layout third-party plugin template in `examples/plugins/avialsync-plugin-particle-tracker/`.
- **Segmentation & morphology (`segmentation.py`):** temporal percentile (`10th`/`50th`/`90th`), masked-EMA, and Beer–Lambert optical-density backgrounds; MAD/Otsu/local-adaptive/hysteresis thresholding, glint rejection, and 12/14-bit `uint16` local texture-variance + pink-ear chroma for albino rodents; sub-pixel intensity moments, 2-state global Viterbi head–tail (`±π`) disambiguation, tail-erosion snout/tail-base extraction, and semicircular arc-stepping larval tail skeletons.
- **State-space & multi-target tracking (`state_space.py`):** Joseph-form linear Kalman + Rauch–Tung–Striebel (RTS) forward–backward smoother, 3-mode Interacting Multiple Model (`Freezing/Hovering`, `Cruising CTRV`, `Ballistic Bout/Dart`), Sequential Monte Carlo (SMC) particle filter, Hungarian (`linear_sum_assignment`) + 2D GMM / EDT-watershed split multi-animal linker emitting multi-animal DLC CSVs compatible with `Fix Identities…`, and calibrated multi-camera epipolar 3D triangulation.
- **Combinable 4-stage wired-animal de-cabling (`de_cabling.py`) & presets (`species_presets.py`):** (i) scale-selective morphological disk opening (`r_wire < r_kernel < r_body`), (ii) squared-EDT ridge-peak torso anchoring immune to cable slack loops, (iii) dual-LED / chrominance / IR headstage rigid-body beacon tracking, and (iv) Kalman Mahalanobis gating + commutator-ray clutter suppression; packaged into presets `flies_walking`, `flies_tethered_wba`, `zebrafish_larval`, `rodent_wireless` (with EzTrack empty-box noise-calibrated freezing), and `rodent_tethered_ephys`.


## 2026-12-27 · D-266 · Click-based ROI physical space calibration, perspective-corrected animal body-form morphometry, 3D/2D form visualization, and `*_physical_3d.csv` Export Changes integration

**Context.** Even after drawing 2D arena ROIs (`D-263`), placing parametric `ArenaProp`s (`D-264`), or running 2D/3D pose trackers (`D-265`), recordings filmed without checkerboard calibration sessions still needed an immediate, evidence-based way to turn clicked ROI/arena landmarks with known physical dimensions into metric `(X, Y, Z)` space (`mm`/`cm`/`m`), map tracked animal keypoints into perspective-corrected physical coordinates and speeds (honoring every `Fix Tracker` `_avialfix.csv` and `Fix Identities` `_avialswap.csv` edit), quantify articulated physical animal body form (`body_length`, `elongation_ratio`, `spine_bend_deg`, `body_width`, `body_form_area`, bilateral `stance_width_*`) and zone/wall/prop occupancy, visualize that metric animal body form in 3D and over 2D video, and export it through `File → Export Changes…` into an `AOLEksLoader`-compatible `*_physical_3d.csv` artifact.

**Decision.**
- **Four zero-checkerboard click calibration modes (`core/roi_calibration.py`, `ui/roi_calibration_dialog.py`, `Edit → Calibrate Physical Space from ROI…`):**
  1. `scale_2pt` (`fit_scale_2pt`): 2 clicked landmarks + known physical length (`mm`/`cm`/`m`).
  2. `homography_planar` (`fit_planar_homography`): `N >= 4` coplanar floor/ROI landmarks (clickable directly or one-click seeded via **Seed from Selected ROI / Arena** from any `RectROI`, `WellGridROI`, `PolygonROI`, `CircleROI`, or `ArenaProp`) solved via Hartley-normalized DLT + `soft_l1` refinement (lens-undistorted when a `CameraModel` is present), with optional per-bodypart height offsets `part_heights` (`z > 0`) for oblique single-camera parallax compensation.
  3. `box_3d_pnp` (`fit_camera_from_roi_3d`): `N >= 6` non-coplanar 3D box/arena floor + wall-top landmarks fitting a centered square-pixel 7-DOF `CameraModel` without `calibration.fit_camera`'s 50-point floor; when `>= 2` cameras carry `box_3d_pnp` fits on shared arena axes, **Apply as Multi-Camera 3D Calibration** (`build_multi_camera_roi_calibration`) promotes them into a live multi-camera `Calibration`.
  4. `arena_frame_3d` (`fit_arena_3d_alignment`): `N >= 3` non-collinear 3D landmarks solving an Umeyama/Kabsch `SE(3)` or `Sim(3)` transform aligning existing 3D pose onto physical arena axes.
  - Per `Rule 8`, fitting always produces an unapplied `PhysicalROICalibration` proposal reporting `rms_px` and `rms_units` and projecting physical `+X`/`+Y` axes and a dashed planar grid over video; **Apply Physical Calibration** executes undoable `SetROICalibrationCommand` (`WindowMutationTarget.set_roi_calibration`), persisted inside `<video>_avialroi.toml` (`[calibration]`) and `.avv` `SessionState.roi_calibrations`.
- **Physical Animal Body Form, live pyramid plots & registered 2D/3D overlay (`core/physical_animal_form.py`, `ui/physical_pose_dialog.py`, `Edit → Map Tracking to Physical Space…`):**
  - `infer_body_form_spec` auto-detects rodent, zebrafish, fly, or single-point topologies (including multi-animal `ind1_…` prefixes); `evaluate_physical_mapped_pose` maps 2D or 3D trajectories into metric `(X, Y, Z)`, perspective-corrected speeds/accelerations, physical body-form morphometry (`body_length`, `nose_to_tail_distance`, `elongation_ratio`, `spine_bend_deg`, `body_width`, `body_form_area`, `stance_width_<pair>`), and spatial zone/wall/prop channels (`active_zone_id`, `in_zone_<zone_id>`, `dist_to_arena_wall`, `dist_to_<prop>`).
  - **Plot Physical Form & Kinematics** runs `DerivedPhysicalPoseWorker` via `MainWindow._run_job` into `cache_root()/sources/physical-pose-<slug>-<uuid>/` (`Rule 4`, `D-160`).
  - **Show Physical Animal Form in 3D & Video** evaluates off-thread and renders under registered overlay layer `"tracking.physical_form"` (`"Physical animal body form"` in `ui/overlay_registry.py`, `Rule 13`, CVD-safe solid spine/limbs + dashed body-ellipse envelope + heading vector arrow on 2D cameras and floor-lifted 3D animal + arena wireframe in `Tracking3DPane`).
- **First-class `File → Export Changes…` artifact (`core/physical_pose_export.py`, `engine/physical_pose_job.py`, `ui/physical_pose_export_ui.py`):**
  - Registers `physical-mapped-pose` in `core/artifacts.py` (`PHYSICAL_MAPPED_POSE` in `ui/export_dialog.py`), offering **Physical mapped tracking & body form — {source}** (`<source_stem>_physical_3d.csv` beside the pose file) whenever `can_export_physical_pose` holds, applying `EditProgram` point corrections and identity swaps off-thread inside `ChangesExportWorker`, and writing a companion `_avialsync.json` (`"artifact_kind": "physical_mapped_pose"`, `"linear_unit"`, `"derived_units"`, `"zone_names"`) that re-imports seamlessly into `AOLEksLoader`.


## 2026-12-28 · D-267 · Functional repairs and workflow completions across menus, import, alignment, annotations, pose proofreading, 2P imaging, and timeline canvases

**Context.** An end-to-end audit of `AvialSync 0.1.18` across menus, dialogs, feedback surfaces, inspector pages, and media/plot/transport canvases identified functional defects and missing analysis controls:
1. **Menus, feedback, CSV/DAQ import, and alignment review:** `Open Proxy` opened a second camera pane instead of rebinding the target pane's media path. `WindowFeedback.report_failure` dropped `PresentedError.recoveries` callbacks, status-bar `Cancel` aborted every background job rather than the active job, and `JobsPanel` lacked per-job cancel controls. `TriggerCSVSource.suggest_trains` skipped non-hinted DAQ headers (`din0`, `ch0`, `ai0`) and lacked `ns` scaling and `active_low` falling-edge pulse detection. `ImportWizard` lacked header `skip_rows`, searchable IANA timezones, and a parse-failure guard on `OK`. `collect_sync_evidence` omitted unplotted pending channels, and `SyncWizard` offered no reversible live timeline preview before acceptance.
2. **Annotations, inspector pages, ROI calibration, props, and 3D markers:** `MARKER_COLUMNS` omitted `t_end` and `duration_s` on CSV export, and `.avv` sessions omitted `MarkerEntry.comment` and ethogram hotkey definitions. `EthogramBar` could not assign mutual-exclusion bout groups, and `ChangesPanel` could not edit existing marker labels, comments, or spans inline. `Values` omitted per-camera frame counts across `A–B` intervals. `ROICalibrationDialog` lacked editable `Src Z` world coordinates and per-anchor pixel residuals, and `ROIDialog` lacked `Update Selected ROI` and `Adjust Handles`. `PhysicalPoseDialog` lacked command-bus undo, live edit auto-refresh, and `Remove Plotted Traces`. `Add 3D Marker` waited for every open camera instead of triangulating once `>= 2` calibrated views were clicked. `Props` lacked `New` and `Rename…`, `OpticalPropControls` lacked configurable thresholds and a `Preview (5 s)` check, and `IdentityPanel` lacked a pose-source selector and `Alt+Up`/`Alt+Down` crossing navigation.
3. **Pose proofreading, 2P imaging, 3D view, and plot/overview/transport controls:** `Fix Tracker` lacked actions to place missing keypoints, mark occluded points `NaN`, revert single points, linearly interpolate `NaN` gaps, or filter visible bodyparts. `ImagingPane` lacked temporal `Mean`/`Max`/`Std` projections, an `All ROIs` contour toggle, numeric display-level readouts, a `µm` scale bar, and `float32` `Full range` probing. `Tracking3DPane` lacked `Top`/`Side`/`Front` orthographic snaps. `PlotPane` dropped context menus, draggable measure pins, `A–B` shading, and `Ctrl+Wheel` zoom outside `Stacked` mode and lacked `Alt+Wheel` Y-gain scaling, `Set Y Range…`, `HeatmapScaleBadge`, and `Center` playhead actions. `TimelineOverview` lacked `Ctrl+Wheel` zoom and constant-phase zoomed viewport dragging, and `Transport` lacked `0.25×` shuttle rates, a reverse-shuttle badge, single-pin `I`/`O` clearing, and typed `UTC`/`Local` time jumps.

**Decision.**
- **8-column bout annotation CSVs, backward-compatible v15 `SessionState`, and `core/ux_commands.py`:**
  - `core/annotation_io.py::MARKER_COLUMNS` expands to `("label", "comment", "t_master", "video_path", "frame_index", "media_timestamp", "t_end", "duration_s")`, writing empty `t_end` and `duration_s` cells for point flags and numeric bounds for range bouts.
  - `SessionState` (schema v15, defaulting cleanly when reading older `.avv` files) adds optional fields `physical_pose_mappings`, `ethogram_slots`, `grid_view`, `plot_row_height`, `bone_mode`, and `bone_thickness`, alongside `MarkerEntry.comment` and workspace `camera_views`.
  - `core/ux_commands.py` defines inverse-carrying `BatchCommand`, `SetEthogramSlotsCommand`, `SetPhysicalPoseMappingCommand`, and `SetPlotViewStateCommand`.
- **In-place proxy binding, error recovery actions, DAQ/CSV import, and reversible sync preview (`ui/controllers/proxy_controller.py`, `window_feedback.py`, `loaders/trigger_csv.py`, `ui/trigger_dialog.py`, `import_wizard.py`, `sync_acceptance.py`, `sync_live_preview.py`, `alignment_nudge.py`):**
  - `on_proxy_finished` switches the target `VideoPane` to the proxy file in place while preserving its `TimeMap`. `NotificationStrip` adds a secondary action button so `WindowFeedback.report_failure` binds `Locate file…`, `Choose settings…`, `Copy diagnostics`, and `Open log`, scopes active-bar cancel to `_active_cancel`, and wires per-row `Cancel` buttons in `JobsPanel`.
  - `TriggerCSVSource` and `TriggerEvidenceDialog` inspect all numeric DAQ columns, support `ns` units and `active_low` falling-edge pulse previews, disambiguate duplicate camera filenames by parent folder, and disable `Use as evidence` when zero trains are ticked. `ImportWizard` adds `skip_rows` (`CSVLoader`), a searchable IANA timezone picker, and blocks unparseable time columns or invalid ISO anchor dates.
  - `collect_sync_evidence` includes unplotted `PlotPane._pending_rows` channels. `SyncWizard` adds a checkable `Preview on timeline` toggle (`apply_live_preview`, `restore_live_preview`) that previews an unaccepted `TimeMap` on live panes and plots without mutating `SessionDocument` or `SyncProvenance` and restores the baseline on cancel or parameter edits. `nudge_sole_sensor` steps a sole loaded sensor by one sample interval when no video is loaded.
  - `File` separates `Save Session` (`Ctrl+S` in place) from `Save Session As…` (`Ctrl+Shift+S`), adds `Open Folder…` (`Ctrl+Shift+O`) and a symmetric single-column `250 px` `EmptyState` (`Open Videos…`, `Open Sensor/Ephys Data…`, `Open Folder…`, `Try the demo session`, and conditional `Recover Unsaved Work…`), keeps `Reset Session` available whenever annotations, edits, or sources exist, and preserves multi-shortcut defaults and search filtering in `ShortcutsDialog`.
- **Ethograms, inline `Edits`, ROI/physical-pose tools, props, `>= 2`-view 3D markers, and `Fix Identities` (`ui/ethogram_bar.py`, `ethogram_dialog.py`, `changes_panel_helpers.py`, `roi_calibration_dialog.py`, `roi_dialog.py`, `physical_pose_dialog.py`, `prop_rename.py`, `optical_prop_controls.py`, `controllers/custom_marker_controller.py`, `identity_panel.py`):**
  - `EthogramBar` and `EthogramConfigDialog` configure `1`–`9` point/bout labels and mutual-exclusion groups (`SetEthogramSlotsCommand`). `ChangesPanel` edits marker labels, comments, `t_start`/`t_end` spans, and 3D marker names inline (`apply_marker_editor`) and batch-deletes selected edits via `BatchCommand`. `ReadoutPanel` displays per-camera frame counts across `A–B` intervals.
  - `ROICalibrationDialog` adds editable `Src Z` world coordinates and per-anchor `Residual` pixel columns. `ROIDialog` adds `Update Selected ROI` and interactive `Adjust Handles`. `PhysicalPoseDialog` routes mapping changes through `SetPhysicalPoseMappingCommand`, auto-refreshes derived traces on pose edits, and adds `Remove Plotted Traces`.
  - `custom_marker_controller` triangulates a 3D marker as soon as `>= 2` calibrated cameras have clicks and updates to N-view triangulation when further views are clicked. `PropsPanel` adds `New` and `Rename…` (`PropRenameDialog`, `rename_saved_prop`), `OpticalPropControls` adds detector thresholds and `Preview (5 s)`, and `IdentityPanel` adds a pose-source selector and `Alt+Up`/`Alt+Down` crossing navigation.
- **Pose proofreading, 2P temporal projections, 3D snaps, and plot/overview/transport controls (`ui/point_edit_actions.py`, `imaging_projection.py`, `tracking_3d_pane.py`, `plot_pane.py`, `plot_modes.py`, `transport.py`):**
  - `Fix Tracker` adds context-menu actions to place missing keypoints (`place_missing_point`), mark occluded points `NaN` (`set_point_to_missing`), revert edited points, linearly interpolate `NaN` gaps (`interpolate_point_edits` via `BatchCommand`), and filter visible bodyparts, alongside `Alt`/header-drag camera tile reordering and workspace-persisted camera zoom/pan.
  - `ProjectingImagingReadWorker` computes off-thread `Mean`, `Max`, and `Std` temporal projections and probes `float32` `Full range` bounds, while `ImagingControls` and `ImagingPane` add an `All ROIs` contour toggle, numeric display-level window readouts, and a calibrated `µm` scale bar. `Tracking3DPane` adds `Top`, `Side`, and `Front` camera snaps.
  - `PlotPane` and `PlotModeCanvas` record layout and pin changes via `SetPlotViewStateCommand`, add `Alt+Wheel` Y-gain scaling, `Set Y Range…`, `HeatmapScaleBadge`, `Center` playhead, and draggable `Measure A`/`Measure B` pins, and forward context menus, measure clicks, `A–B` shading, and `Ctrl+Wheel` zoom across `Stacked`, `Grouped`, `Overlaid`, and `Heatmap` modes. `TimelineOverview` adds `Ctrl+Wheel` zoom and constant-phase zoomed viewport dragging, and `Transport` adds `0.25×`–`8×` `J`/`K`/`L` shuttle stepping with a reverse-direction badge, single-pin `I`/`O` clearing, and typed `UTC`/`Local` time jumps.


## 2026-12-29 · D-268 · Calibrated 4-angle 3D-to-2D demo with synced horizontal ladder prop, uncluttered prop/3D labels, 11-region Demo Mode guide, and visual-media workspace dominance

**Context.** Reviewing the built-in `avialsync demo` session, the Demo Mode workspace guide, and the first-open media/plot proportions exposed four usability and visual-clarity gaps:
1. **Uncalibrated synthetic demo and disabled 2D proofreading tools:** `ensure_demo_data` previously encoded abstract geometric test patterns without a `pose-3d/calibration.toml` rig model, a physical prop, or per-camera 2D `overlay2d` pose tables, and `load_demo` imported `pose.csv` without a tracking role (plotting 36 raw coordinate rows instead of 6 sensor/ephys traces and leaving `Fix Tracker` and `Show Original Tracking` greyed out).
2. **Default 2D/3D label clutter on ladders and 3D tracking:** `tracking.3d_point_labels` defaulted to `True` while 2D `tracking.point_labels` defaulted to `False`, and `PropsApp` / `prop_support_drawing` drew auto-numbered `"Rung 1"` .. `"Rung N"` text captions over every ladder step across 2D cameras and the 3D view.
3. **Unannotated status-bar controls and redundant badge in `DemoSplashDialog`:** `capture_demo_regions` stopped at `Transport` (`scrubber`), omitting the status bar's left live status readout (`Status: Ready`) and right `Cache: …` / `Tasks` controls, while the header showed a redundant `DEMO MODE` pill beside the title.
4. **Plot-dominated vertical splits and 4-camera horizontal strip letterboxing:** stale `splitter/proportions_v2` entries with `vertical[0] < 0.55` left plots taller than the visual media row, opening an imaging stack without videos still reserved 67 % of the top row for an empty video column, and loading four `16:9` cameras into a `1 × 4` strip shrunk each picture instead of engaging a `2 × 2` grid.

**Decision.**
- **3D-referenced 4-camera calibrated demo with synced horizontal ladder and quadrupedal rodent gait (`demo_scene.py`, `demo.py`):**
  - `demo_scene.py` defines one 3D world scene (`mm`, `+Z` up) pairing a 9-part tracked forelimb-and-head gait (`TRACKING_PART_NAMES`) and diagonally synchronized untracked rodent hindlimbs, pelvis, pinnae, and balancing tail with an 11-rung `Horizontal Ladder` prop (`RUNG_COUNT = 11`, `24.0 mm` spacing, `support="side_rails"`, solved `pose-3d/Horizontal Ladder_prop.toml`) so both forepaw and hindpaw stance steps plant at `Z = 0.0 mm` on physical rung `X` coordinates.
  - Four multi-angle pinhole `CameraModel`s (`pose-3d/calibration.toml`: `camera_1` front-left 3/4 CFR, `camera_2` side-oblique CFR with `+1.234 s` offset, `camera_3` overhead-right CFR with `3600 ms/h` clock drift, and `camera_vfr` rear-right 3/4 VFR) project the 3D scene at `t_master = TimeMap(offset, drift_ms_per_hour).to_master(t_source)` into un-dotted `640×360` `.mp4` frames and four frame-matched `pose_camera_*.csv` 2D tracking tables (`TRACKING_SCORER = "DLC_3Dv5"`, overwriting stale rig files on upgrade and publishing via `artifact_io.replace_atomic`).
  - `load_demo` sets `DEMO_CHANNEL_COUNT = 6`, routes `pose.csv` as `role="pose3d"` and `pose_camera_*.csv` as `role="overlay2d"`, adopts `calibration.toml` and `Horizontal Ladder_prop.toml` quietly once the cameras open, and enables `Fix Tracker` and `Show Original Tracking` out of the box while keeping `tracking.reprojection`, `tracking.reprojection_skeleton`, `tracking.point_labels`, and `tracking.skeleton_2d` off by default for user exploration.
- **Uncluttered prop and 3D overlay defaults (`ui/overlay_registry.py`, `ui/props_app.py`, `ui/prop_support_drawing.py`, `ui/prop_overlay.py`, `ui/tracking_3d_pane.py`):**
  - `tracking.3d_point_labels` (`3D body-part names`) defaults to `False`, matching 2D `tracking.point_labels`.
  - Auto-numbered generic step captions (`"Rung N"`, `"Step N"`, `"Rung N (est.)"`) are suppressed on 2D and 3D ladder overlays (rendering `4×4` rail caps) while preserving custom user step names, irregularity tags (`"missing rung"`), `Props` inspector step lists, and `.avialprop.toml` exports.
- **11-region `Welcome to Demo Mode` workspace guide (`ui/demo_splash.py`, `ui/demo_splash_layout.py`):**
  - `DemoSplashDialog` replaces the decorative `DemoModeBadge` header pill with a plain `Welcome to Demo Mode` heading (`TypeRole.HEADING`), and `demo_workspace_ready` waits for `Tracking3DPrepareWorker` to install 3D points when `_pose_3d_sources` is non-empty.
  - `capture_demo_regions` splits `window.statusBar()` into non-overlapping `status_bar` (`Status Bar`, left readiness and tool hints) and `cache_tasks` (`Cache & Tasks`, right cache footprint and background jobs), ordering the three bottom callouts (`status_bar`, `scrubber`, `cache_tasks`) by horizontal anchor target (`_horizontal_anchor_x`) so all 11 boxes, cards, and Bezier leader arrows stay separate and monotonic across window and dock layouts.
- **Visual-media workspace dominance and 4-camera `2 × 2` auto-grid (`ui/controllers/workspace_layout.py`, `ui/imaging_integration.py`, `ui/video_grid.py`, `ui/menus/view.py`, `ui/controllers/video_controller.py`, `ui/readout_panel.py`):**
  - `workspace_layout` rotates persistence to `splitter/proportions_v3`, ignores saved `vertical` splits with `vertical[0] < 0.55` so visual media keeps the `420:200` (`68:32`) dominant default, and adds `WorkspaceLayout.sync_visual_media_layout` so opening `Imaging` with zero videos hides `video_column` and gives `ImagingPane` 100 % of the top row width (restoring `video_column` when a video opens or imaging closes).
  - `VideoGrid` adds `grid_mode_changed`, `set_user_grid_mode`, and `auto_enable_grid_for_multi_camera`, switching `MainWindow` to a `2 × 2` grid automatically when four or more cameras load unless the user has manually toggled `View → Grid View`.
  - `ReadoutPanel` pools single-source flat `_ChannelReadout` rows in place across channel visibility toggles and defers rebuilds while the `Values` page is hidden, keeping 32-channel hide/show callbacks well below the 25 ms UI responsiveness floor.


## 2026-12-29 · D-269 · End-to-end physical props, 14-shape `ArenaProp` geometries, click-placed 3D/1-cam `Ball`, Rule-8 staged optical tools, cross-frame interaction math, and `.avv` prop/derived persistence

**Context.** A comprehensive read-only functionality and headless runtime audit across all five physical-prop families (`Wheel`, `Ladder`, `Belt`, `Ball`, and `Arena`), `Optical & Interaction Tools`, `Pick Prop Tracking Features…`, `Arena ROIs & Masks…`, `Calibrate Physical Space from ROI…`, `Map Tracking to Physical Space…`, `Inspector → Edits`, and `.avv` persistence uncovered core geometry, UI/UX, and session round-trip defects:
1. **Core apparatus geometry, visual-keyframe interpolation, and CSV round-trip (`core/`, `engine/`, `loaders/`):** `BallProp` lacked click-based 3D sphere or 1-camera 2D rim-circle placement and 1-camera uncalibrated FicTrac tracking, and `OpticalPropWorker` wrote FicTrac columns `quat_w, quat_x, quat_y, quat_z` (hijacked by `AOLEksLoader` as an `_x/_y/_z` 3D pose, dropping `omega_rad_s`/`quality` and discarding `time`). `*_physical_3d.csv` re-imports ignored `time_s` (fabricating 30 fps timestamps) and computed un-rebased UTC `fnum`. Visual-only `BeltProp` and `BallProp` left intermediate 3D/2D landmarks `NaN` between keyframes and produced all-`NaN` closed-belt `travel`/`speed` when `lap` was unset; clockwise 4-corner belt clicks rotated roller axles 90°; 1-camera side-view belts leaked `(s, y, 0)` into other calibrated cameras' 2D exports. `Rotarod` and `Pendulum` evaluated against raw UTC `master_times` (`~1.7e9 s`, yielding `3.4e8 RPM` and radian aliasing), `Pendulum` hardcoded `g = 9810 mm/s²` regardless of `units` and lacked derived kinematic channels, `y_maze`/`t_maze`/`radial_arm` demanded non-existent cardinal clicks, `plus_maze` lacked open/closed arms and closed-arm 3D walls, `open_field_box`/`circular_arena` keyhole bridges distorted zone edge distances and centroids, `barnes` `target_hole` lost tie-breaks in `active_zone_id`, and `ARENA_SHAPES` lacked `multi_well` and `operant_lever`.
2. **Animal–prop interactions, cross-frame physical-pose distances, and `Props` / `3D` UX (`core/`, `ui/`):** `compute_prop_animal_interactions` emitted 100 % `NaN` CSVs on 2D poses against non-Arena props, ignored `Wheel.world_per_unit`, froze dynamic props at `0.0`, and ignored unmaterialized `Fix Tracker` / `Fix Identities` edits; `evaluate_physical_mapped_pose` subtracted raw stereo-world prop coordinates directly from arena-local `(u, v, w)` or 2D ROI-calibrated animal coordinates; `available_calibration_choices` offered Camera A's 2D ROI homography to Camera B and `_resolve_authority` injected unrelated `ArenaProp`s into ROI jobs. In `Props`, `ArenaPropControls` hid maze/Barnes/zone/pendulum spinboxes and stripped custom TOML params on `Save`, allowed 0-point invisible ghost `Arena` saves, cloned duplicates when `Name` was edited before `Save`, popped committed `SessionDocument` commands on `Ctrl+Z` during active click drafts, cancelled drafts on `Pan Videos` + `Escape`, and excluded visible 3D props/wheels from `Tracking3DPane` scene bounds while drawing all 3D extrapolated/zone segments solid.
3. **Rule-8 optical staging, 1-camera exports, `Edits` / `ROIDialog`, and `.avv` session persistence (`core/session.py`, `ui/`):** `OpticalPropController` wrote `*_optical_*.csv` sidecars beside recordings *before* `PropProposalReviewDialog` acceptance, `_apply_wheel_proposal` retained old encoder bindings instead of switching to the accepted optical CSV, `_apply_belt_proposal` discarded continuous travel bindings, and `OpticalPropControls` omitted `"beam_occlusion"` (dark beam breaks), `"articulated"` lever/door detection, an Operant ROI selector, and a Pose source selector. 1-camera uncalibrated `ArenaProp`s had zero export targets (`targets=[]`) and 1-camera dynamic props could not export kinematics via `Export Changes…`. `ChangesPanel` omitted props, ROIs, and calibrations, `ROIDialog` hid `WellGridROI` grid fields on selection and lacked polygon vertex insertion/deletion, and `.avv` reload lost plotted `prop_derived:*` / `physical_pose:*` traces, live `Physical Animal Form`, synthetic operant TTL triggers, and self-contained prop definitions.

**Decision.**
- **Click-fitted 3D & 1-camera `BallProp`, 14-shape `ArenaProp`, annular `ArenaZone.holes`, and UTC/unit-safe prop kinematics (`core/ball_fit.py`, `arena_shapes.py`, `arena_props.py`, `arena_prop_io.py`, `belt_rollers.py`, `prop_tracking_kinematics.py`, `prop_tracking_eval.py`, `prop_feature_catalog.py`, `prop_eval_helpers.py`, `prop_kinematics_helpers.py`, `loaders/aol_eks_loader.py`):**
  - `core/ball_fit.py` adds `fit_ball_3d` (2-point centre+surface or `>= 4`-point non-coplanar sphere fit), `fit_ball_2d_circle` (`>= 3` rim clicks), and `ball_from_camera_circle` (calibrated ray back-projection or 1-camera pixel sphere), paired with orthographic 1-camera FicTrac (`camera_model=None`) and CSV header `time,quat_w,quat_qx,quat_qy,quat_qz,omega_deg_s,quality` (`CSVLoader` round-trip, never hijacked as 3D pose).
  - `ARENA_SHAPES` expands to 14 shapes by adding `multi_well` (`rows`, `cols`, `well_radius`, `pitch`; 4 corner clicks) and `operant_lever` (`[closed_pos, open_pos]`, `width`; 2 clicks); `y_maze` and `t_maze` place hub-first physical clicks (`fit_t_maze_affine`), `plus_maze` emits named `open_arm_1..2` / `closed_arm_1..2` zones and vertical 3D closed-arm walls, `radial_arm` scales defaults by `units` with configurable `arm_count`, `ArenaZone.holes` models keyhole-free annular `border`/`rim` polygons with exact hole-subtracted centroids and edge distances, and `barnes` prioritizes `target_hole` in `active_zone_id`.
  - `Rotarod` and `Pendulum` anchor elapsed time to `start_time_s` (when `> 0`) or `master_times[0]` with `% math.tau` phase reduction; `Pendulum` scales gravity by `units` (`mm`/`cm`/`m`), auto-orients top pivot vs lower bob, and exposes `angle_deg`, `angular_velocity_deg_s`, and `bob_speed` derived channels.
  - `rollers_from_corners` normalizes CW/CCW vs paired 4-corner ordering; visual `BeltProp` auto-unwraps shortest-path modular loop travel when `lap is None` and interpolates intermediate 3D/2D `surface_mark` coordinates (alongside SLERPed intermediate `landmark_0..2` on visual `BallProp`); `project_prop_to_camera` prevents 1-camera `BeltProp`/`ArenaProp` projections onto other cameras; `anchor_clicks` persists per-anchor multi-camera click grouping for `resolve_with_calibration(prop, cameras)`; and `AOLEksLoader` preserves exact VFR/synced `time_s` and morphometry/zone columns on `*_physical_3d.csv` re-imports.
- **2D & shared-frame animal–prop interactions, full 14-shape `Props` editing, draft `Ctrl+Z`, and 3D prop framing (`core/prop_animal_interactions.py`, `physical_animal_form.py`, `ui/arena_param_fields.py`, `arena_prop_controls.py`, `ball_placement_controls.py`, `props_panel.py`, `props_app.py`, `prop_click_modes.py`, `undo_adapter.py`, `tracking_3d_pane.py`):**
  - `compute_prop_animal_interactions` evaluates moving props at each sample timestamp `times[i]`, scales `Wheel` distances by `1 / wheel.world_per_unit`, excludes `missing`/`raised`/`lowered` steps from `_slip_plane_for` (and `missing` steps from solid support), and supports 2D poses against 1-camera and calibrated `Ladder`, `BeltProp`, `Wheel`, and `BallProp` loci. `evaluate_physical_mapped_pose` transforms 3D prop loci into the active `ArenaProp` or `ROICalibration` rigid frame (with `mm`/`cm`/`m` unit conversion) before computing `dist_to_<prop>`.
  - `ArenaPropControls` and `arena_param_fields.py` expose all shape parameters across all 14 shapes, merge `existing.params` on `Save` so custom TOML keys are preserved, and disable 0-anchor ghost `Arena` saves. Editing `Name` on a selected saved prop renames and updates it in place as one `BatchCommand` (`New` enters fresh record mode), `_WheelSetupDialog` accepts spaces in wheel names, `BallPlacementControls` provides 3D and 1-camera circle click placement with 2D back-hemisphere and `valid_distortion_mask` culling, `StepDraft` seeds existing clicks for single-point `Previous`/`Next` re-clicking with accurate 1-camera prompts, `UndoActions` pops active draft clicks on `Ctrl+Z`, `handle_escape_key` exits `Pan Videos` before cancelling drafts, and `Tracking3DPane` includes visible 3D props/wheels in scene bounds while rendering `is_solid=False` extrapolated/zone segments dashed.
- **Rule-8 temp-staged optical proposals, camera-scoped physical calibration, 1-camera kinematics exports, `Edits` / `ROIDialog` polish, and `.avv` prop/derived restoration (`core/session.py`, `core/artifact_io.py`, `ui/optical_prop_staging.py`, `optical_prop_controls.py`, `optical_prop_preview.py`, `analyzer_host.py`, `physical_pose_export_ui.py`, `prop_tracking_export.py`, `session_prop_restore.py`, `changes_panel_props.py`, `roi_dialog.py`, `roi_handles.py`, `roi_calibration_helpers.py`, `controllers/rig_paths.py`, `controllers/session_controller.py`):**
  - `stage_optical_csv` stages background optical wheel/belt/ball CSVs in a disposable temp folder outside both `cache_root()` and recording folders (`Rule 8`), publishing beside the recording via `write_event_timeseries_csv` (`OpticalPropWorker._write_csv` and `publish_accepted_optical_csv` ensuring `<video_root>/pose-3d` exists before `artifact_io.publish`) only on proposal acceptance and deleting staged files on cancel/dismiss. `bound_task_to_preview_window` uses `frame_index_at` (`Rule 6`), `_apply_wheel_proposal` replaces old bindings with the accepted optical CSV, `_apply_belt_proposal` binds continuous `BeltBinding(channel="travel")`, and `OpticalPropControls` adds `"Dark beam break (occlusion)"`, `"Articulated lever / door"`, an Operant ROI selector, and an `EditProgram`-aware Pose source selector.
  - `available_calibration_choices` scopes 2D ROI calibrations strictly to their owning camera, and `_resolve_authority` never injects unselected `ArenaProp`s into ROI calibration jobs. `prop_camera_map` and `available_prop_targets` expose 2D camera and kinematics CSV exports for 1-camera `ArenaProp`, `BeltProp`, and `BallProp` apparatuses while keeping configured/bound/plotted props selected in `prop_export_items`.
  - `ChangesPanel` lists and undoably deletes saved Physical Props, Arena ROIs, and Physical Calibrations/Pose Mappings; `ROIDialog` syncs `WellGridROI` fields on selection and adds undoable `PolygonROI` vertex insert/delete with zoom-scaled press-drag handles; `roi_calibration_helpers` scales seeded anchors to video dimensions and routes multi-camera 3D PnP `calibration.toml` writes through undoable queued artifact writes.
  - `SessionState` (schema v15, backward-compatible defaults) adds `plotted_derived_sources`, `live_physical_form_source`, and `props_snapshot` (logical-source-pinned v3 TOMLs relinked on load, alongside `_trigger_configs` persistence for synthetic operant TTLs and `rig_paths.pose3d_dir` per-camera folder preservation), restoring derived plots, pinned channels, live 3D/2D `Physical Animal Form`, operant triggers, and props cleanly across `.avv` save/reopen.


## 2026-12-31 · D-270 · Built-in zebrafish freely-swimming behavior and 2P calcium imaging session scanner, multi-trial joining, polygon Cellpose ROI overlays, and multi-plane keyboard navigation

**Context.** Zebrafish behavioral and two-photon (2P) calcium imaging experiments store multi-modal recordings across coupled HDF5 containers and sidecars that generic single-file loaders cannot assemble on one clock:
1. **Freely-swimming behavior folders:** `<experiment>.hdf5` stores `/repeat<RR>/raw_data/fish<FF>/freely_swimming_tracking_data` (normalized `[-1, 1]` arena positions, `accumulated_orientation` in degrees, and 30-point egocentric midline offsets), `stimulus_information`, and swim bouts (`interpolated_data/fish<FF>/bout_data` or PyTables `all_bout_data_pandas` where `block0_values` holds stimulus-trial-relative seconds while `block1_values`/`block2_values` store `int64` `datetime64[ns]` Unix wall-clock timestamps `start_time_absolute`/`end_time_absolute`) alongside `*_freely_swimming_full_movie.mp4` and `*_background_movie.mp4`. Newer camera MP4 containers declare a nominal 90 fps header rate while the actual hardware exposure timestamps in `<video_stem>.hdf5:/timestamps` run at ~44.2 Hz (over 900 s of container duration error across a 30-minute take), and parent collection folders contain multiple sequential experiments at different camera resolutions (e.g. `1312×1312` and `2048×2048`).
2. **Two-photon imaging + 300 Hz tail-tracking + Cellpose folders:** `<experiment>.hdf5` stores per-plane groups `repeat<RR>_tile<TTT>_z<ZZZ>_<WWW>nm` (often acquired in reverse Z order when `@flip_z_planes = True`, so alphabetical `z000` finishes asynchronous probing before earlier `z001` in `imaging_information[:, 0]`), motion-corrected `mc_data/fish00/imaging_data_channel0`, unregistered `raw_data/fish00/imaging_data_channel0` (~45 px drift relative to segmentation masks), and 1.6M-row 300 Hz `tail_tracking_data` (or PyTables `all_tail_data_pandas` `time_absolute` `datetime64[ns]` blocks). Companion `<experiment>_preprocessed_data.h5` files hold `imaging_data_channel0_time_averaged` and `cellpose_segmentation/{masks, F, unit_names, unit_contours}` (`9999` background, `10000..` cell IDs), accompanied by UTF-8-BOM curated ROI tables (`torus_cells.csv` with header `plane,cell_id,...` where `unit_name = 10000 + cell_id`) and static registration outputs (`.tif`, `.nrrd`, `.png`) that should not be imported as time-indexed media.
3. **Enclosed container object caching, polygon ROI contours, and workspace focus traps:** `CacheManager.generate_key` previously required `path.exists()` directly rather than resolving `container_of(path)` for distinct `TimeSeriesSource` streams inside one `.hdf5`/`.h5` file, `ImagingPane` drew axis-aligned `roi_boxes` rectangles without polygon `unit_contours` rendering or cross-plane `Left`/`Right` frame stepping, and non-editing `QTreeWidget`/`QComboBox` widgets plus sticky `QLineEdit.isModified()` flags blocked single-key transport and frame-step shortcuts after sidebar or spinbox interaction.

**Decision.**
- **Modular built-in plugin suite (`loaders/zebrafish_format.py`, `zebrafish_inspect.py`, `zebrafish_video.py`, `zebrafish_pose.py`, `zebrafish_tracking.py`, `zebrafish_imaging.py`, `zebrafish_roi.py`, `zebrafish_session.py`, registered in `core/registry.py` and `pyproject.toml`):**
  - `ZebrafishSessionSource` (`"Zebrafish Behavior & 2P Session"`) claims single experiment folders (`0.95`), standalone zebrafish `.hdf5`/`_preprocessed_data.h5` files (`0.92`), parent multi-experiment collection folders (`0.90`), and multi-folder drops (`scan_together`). Multi-experiment collections sort trials chronologically, rebase them sequentially back-to-back with a `1.0 s` inter-trial gap and `SessionLayout.segments`, join videos into one shared `ZebrafishVideoSource` pane via `SegmentedReader`, join 2D multi-fish pose (`ZebrafishPoseSource`) using each trial's own video `(width, height)`, and join behavioral/stimulus/bout traces (`ZebrafishBehaviorSource`). Both video and 2P imaging are pre-selected when present, while `*_background_movie.mp4` and unregistered `raw_data` 2P stacks use singleton `_exclusive_group` keys so they default to `Skip` in `BatchImportDialog`. Static `.tif`/`.tiff`/`.nrrd`/`.png` files are ignored.
  - `ZebrafishVideoSource` binds HDF5 frame timestamps (`<video_stem>.hdf5:/timestamps` or `/repeat<RR>/raw_data/freely_swimming_full_movie_timestamps`) via `exact_time_mapping()` for both standalone MP4 drops (`can_open = 0.95`) and multi-part joined manifests (`<first_mp4>/zebrafish_joined_video`).
  - `ZebrafishPoseSource` transforms `(x_position, y_position, accumulated_orientation)` and egocentric `(midline_x, midline_y)` offsets to pixel space `((x_arena + 1)/2 * W, (1 - y_arena)/2 * H)` with multi-animal `PoseSchema` (`fish00..fishNN`) and spine `SessionLayout.skeleton`, slicing only requested HDF5 columns on single-channel reads.
  - `ZebrafishBehaviorSource` reads PyTables `datetime64[ns]` absolute timestamps (`read_pandas_block_column`) for `all_tail_data_pandas` and `all_bout_data_pandas` so trial-relative `block0_values` never underflow Unix `epoch_origin`, and paints `stimulus_information` and `swim_bout_active` onto 25 Hz uniform per-repeat grids (`paint_interval_grid`) so bimodal step edges never trip `build_gap_mask`.
  - `ZebrafishImagingSource` labels multi-plane `repeat<RR>_tile<TTT>_z<ZZZ>_<WWW>nm` groups chronologically (`Plane 1/N · ...`), configures physical `pixel_size_um` scale bars from `@dx`, and exposes a 2-channel stack (`("2P Motion-Corrected", "Cellpose ROI F")`, falling back to `"2P Time-Averaged"` when `<experiment>.hdf5` is absent) where Channel 1 paints live `F[:, t]` onto a precomputed pixel-to-unit LUT (`9999` background → `NaN`). `ZebrafishROISource` names traces concisely as `z<N>_roi<unit_id>` for compact plot-gutter labels and plane-aware bidirectional `ui/roi_linking.py` selection, applies curated `plane,cell_id,...` CSVs (`10000 + cell_id`) to `ChannelInfo.shown` and `ChannelInfo.description` (falling back to top-10 variance ROIs when no curated CSV exists), and `CSVLoader.can_open` returns `0.0` on `plane,cell_id` ROI tables.
- **Shared headless interval-grid & ROI contour primitives, unified HDF5 chunk cache, container-backed cache keys, multi-plane bounds/stepping, and populated-workspace focus reclamation (`core/interval_series.py`, `core/imaging_rois.py`, `core/cache.py`, `core/source.py`, `loaders/hdf5_io.py`, `loaders/joined_parts.py`, `loaders/nwb_stack.py`, `loaders/nwb_roi_grid.py`, `ui/imaging_*.py`, `ui/roi_linking.py`, `ui/controllers/timebase.py`, `ui/controllers/window_shortcuts.py`, `engine/player.py`):**
  - `core/interval_series.py` (`strictly_increasing_indices`, `sample_interval_grid`) centralizes rate-capped uniform interval-grid sampling for `NWBLoader` and `ZebrafishBehaviorSource`. `core/imaging_rois.py` (`trace_mask_contour`, `extract_label_mask_rois`, `extract_cropped_mask_rois`, `paint_roi_values_on_lut`) centralizes 2D segmentation mask/crop bounding boxes, simplified outer boundary polygon contours, and vectorized `F(t)` LUT painting across `NWBStackSource` (`plane_rois_for_series`), `NWBRoiGridSource`, and `ZebrafishImagingSource`.
  - `loaders/hdf5_io.py::open_readonly_hdf5` combines `locking=False` (for read-only SMB/NFS/external shares) with a 128 MiB raw-data chunk cache (`rdcc_nbytes`) across NWB, generic HDF5 imaging, AOL microscope/ribbon-scan, and zebrafish loaders, and `loaders/joined_parts.py::JoinedVideoSource` generalizes per-part HDF5 hardware frame-timestamp bindings (`exact_mapping.npz`) and `probe_video_dimensions()`.
  - `CacheManager.generate_key` falls back to `container_of(path)` when `path` names a virtual stream inside an existing container file on disk, keeping per-stream cache directories distinct under `cache_root()` while invalidating on container edits.
  - `ImagingMetadata` adds `roi_contours`, `ZebrafishImagingSource` and `HDF5ImagingLoader` open HDF5 files with a 128 MiB raw-data chunk cache (`rdcc_nbytes`) so large gzipped multi-frame chunks (e.g. `52×799×399` `uint16` = 33 MB) stay cached across frame reads, `ImagingPane` tracks `_view_revision` rather than dropping completed in-flight frames when `_last_index` advances during fast playback or held arrow keys, and `ImagingFrameView` caches the `All ROIs` polygon outlines in a transparent `QPixmap` layer. `ImagingPane` inserts stacks in chronological `_stack_master_start` order, auto-switches planes when another registered stack covers `t_master`, steps `Left`/`Right` across all registered stacks, auto-enables `All ROIs` when polygon contours are present, and performs point-in-polygon hit-testing (`_point_in_or_on_polygon`), while `timebase.apply_timeline_bounds` restores `SessionTimebase.playhead_auto_clamped` to `lo` when earlier sources expand bounds leftward.
  - `Player.jump_relative` scales `Shift+Left`/`Shift+Right` jumps by `max(1.0, rate)` during active playback, re-anchors `MasterClock` without stalling tick advancement, and keeps discrete `step_frame` and `jump_relative` seeks synchronous across `Tracking3DPane` and `ReadoutPanel`, while `Transport` enables `autoRepeat` on its step and jump buttons. `WindowShortcutController` registers all printable single-character shortcuts, respects open popups and modals, reclaims single-key shortcuts from non-editing `QAbstractItemView`, non-editable `QComboBox`, and read-only text views, disposes `BatchImportDialog` with immediate workspace focus restoration, and releases text/spinbox focus cleanly on `Escape`, `Return`, filter clear, spinbox commit, or clicks on `ImagingFrameView` and `PlotPane`.
- **Imaging pan toggle, optional `ROI names` checkbox, video `Tracking points` switch, non-B-frame MP4 header indexing, grouped HDF5 trace import, and cache-delete / session restore (`engine/mp4_index.py`, `engine/pyav_reader.py`, `engine/segmented_media.py`, `engine/importer.py`, `loaders/zebrafish_behavior_chunks.py`, `loaders/zebrafish_pose.py`, `loaders/zebrafish_video.py`, `loaders/zebrafish_session.py`, `loaders/aol_*.py`, `ui/imaging_frame_view.py`, `ui/imaging_controls.py`, `ui/imaging_projection.py`, `ui/view_toolbar.py`, `ui/source_records.py`, `ui/mutation_target.py`, `ui/controllers/session_controller.py`, `ui/controllers/cache_controller.py`, `ui/controllers/import_controller.py`):**
  - `ImagingFrameView` adds a checkable `Pan imaging view` glyph button beside `Reset zoom` (`OpenHand`/`ClosedHand` cursor when `zoom > 1.0`, left-drag panning without triggering `pixel_clicked` ROI jumps, and `Escape` exit via `prop_click_modes`). `ImagingControls` adds an optional `ROI names` checkbox beside `All ROIs` (`False` by default) controlling text labels on `All ROIs` contours/boxes and `roi_highlight`.
  - `ZebrafishPoseSource._build_schema` marks pose channels `shown=True` (with a fallback check in `import_controller.on_import_finished` for routed pose roles whose channels default to all-`False`), and `ViewToolbar` binds a `Tracking points` `ActionCheckBox` directly to `window._overlay_actions["tracking.points"]` (Rules 13 & 15). `ZebrafishVideoSource.display_name()` (`"Video (HDF5 Timestamps)"`) and `ZebrafishPoseSource.display_name()` (`"2D Midline Tracking (HDF5)"`) provide unique, rig-neutral plugin names, and `segmented_media.write_exact_mapping` centralizes cached joined-video `.npz` timestamp writes.
  - `mp4_index.mp4_index_table` builds `(pts_seconds, keyframe_indices)` directly from MP4/MOV `stream.index_entries` whenever the stream has `has_b_frames == False`, no `ctts`/`cslg`/`moof` boxes (`mp4_has_reordering_atoms`), and leading packets match index entry timestamps (rejecting `elst` edit-list shifts while keeping B-frame/reordered containers on sorted `container.demux()`). Together with `ZebrafishBehaviorSource.iter_channel_groups` (`zebrafish_behavior_chunks.py`: shared timestamps and single HDF5 passes per clock group, column-by-column reads on column-chunked 300 Hz tail datasets), `CHUNK_ROWS = 262_144` contiguous slices in `ZebrafishPoseSource`, `keep_open <= 128` in `ImportWorker`, and `open_readonly_hdf5` across all `aol_*.py` HDF5 readers, cold-cache opening and post-cache-deletion re-import on external USB drives finish in ~2.4 s (2P + 300 Hz tail) and ~1.2–3.5 s (34.4 GB MP4s + 100-channel pose + 29-channel behavior).
  - `source_records.explicit_timeseries_loader_for` resolves session-declared `SensorEntry.loader_id` classes whose standalone `can_open` is `0.0` across `session_controller.restore_session` (`.avv` open and `File → Cache` re-import) and `WindowMutationTarget.add_source` (Undo of Remove), `cache_controller._remove` preserves `item_labels`, `coverage_groups`, `declared_epochs`, and `trial_epochs` across `reset_session`, and `zebrafish_session.align_cross_day_drop` rebases drops `> 86,400 s` from an already-loaded session epoch to `0.0 s` with an informational warning (`Rule 10`).
  - `visual_operant_detectors.py`, `optical_prop_kinematics.py`, `roi_calibration.py`, and `dandi_open.py` defer `scipy` and `DANDILinkWorker` imports to call time while `plugin_controller.seed_plugin_menu` (`ui/menus/file.py`) seeds static `File → Plugins` actions without blocking `MainWindow.__init__()` on background `LoaderRegistry` discovery (~1.2 s faster cold launch). `core/imaging_display.py::compose` accumulates planar `[0..255]` `float32` channels using in-place `np.fmax`/`np.fmin` NaN clamping and deduplicated `uint8` channel conversion (~2× faster 2-channel moving-average render), `ui/label_stamps.py::draw_haloed_label` caches dark-outlined `QPixmap` label stamps for 2D pose and 2P ROI names (~85× faster 50-label blitting while falling through when tests monkeypatch `QPainterPath.addText`), and `ImagingPane.set_cursor` omits the default `0` revision argument so 2-arg benchmark worker stubs continue to run unchanged.




