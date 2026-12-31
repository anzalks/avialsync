# ARCHITECTURE.md

## 1. Repository layout (complete — the authoritative map of what lives where)

```
avialsync/                          # repo root = GitHub repo `avialsync`
├── pyproject.toml                    # hatchling; deps `av` (PyAV) + bundled ffmpeg; extras: [dev], [docs];
│                                     #   entry point `avialsync`; groups `avialsync.loaders`, `avialsync.sessions` & `avialsync.analyzers`
├── README.md                         # user-facing: what/GIFs/install (`pip` first, standalone installers second)
├── LICENSE                           # AGPL-3.0-or-later (D-069, D-076; supersedes D-003)
├── CITATION.cff                      # release citation metadata (bundled into wheel/installers for Help → Cite)
├── CONTRIBUTING.md  CODE_OF_CONDUCT.md  SECURITY.md
├── .readthedocs.yaml                 # Ubuntu 24.04 + Python 3.12 Sphinx build (warnings as errors)
├── .gitignore                        # incl. tests/fixtures/ (generated), dist/
├── .githooks/                        # commit-msg / pre-commit hooks (AGENTS.md attribution guard)
├── .pre-commit-config.yaml           # ruff check+format, basic hygiene hooks
├── requirements/                     # pinned CI & release dependency sets (`ci-py3.11.txt`, `ci-py3.12.txt`)
├── archive/plans/                    # completed and parked executable phase plans (record only)
│
│   # ---- agent & planning docs (repo root, read by all models) ----
├── AGENTS.md                         # canonical rules; CLAUDE.md / GEMINI.md are pointers to it
├── CLAUDE.md
├── GEMINI.md
├── BLUEPRINT.md                      # phases & exit criteria
├── ARCHITECTURE.md                   # this file
├── DECISIONS.md                      # ADR log D-001..
├── HANDOUT.md                        # model handout: module map, API, traps, shortcuts
├── PROMPTS.md                        # per-task kickoff prompts
├── TESTING.md                        # test strategy + edge-case matrix
├── CHANGELOG.md                      # release history (`Unreleased` + tagged versions)
│
├── src/avialsync/                  # the installable package (src layout — import avialsync)
│   ├── __init__.py                   # __version__ single source (read by pyproject)
│   ├── __main__.py                   # CLI: `avialsync [--version]` / `demo` / `open <path>` / `plugin-check`
│   ├── demo.py                       # in-process PyAV sample-session generator (`avialsync demo`)
│   ├── logging_setup.py              # deduplicated console logging configuration (`AVIALSYNC_LOG_LEVEL`)
│   ├── core/                         # HEADLESS — must never import PySide6 (test-enforced)
│   │   ├── timeline.py               # MasterClock, TimeMap(offset, drift, exact), PlaybackState
│   │   ├── video_timing.py           # single frame-selection authority (`frame_index_at`, last pts <= t; D-075)
│   │   ├── document.py / commands.py # headless command bus + inverse-operation undo commands (D-087)
│   │   ├── settings_schema.py        # single settings registry for Preferences & defaults (D-092)
│   │   ├── session.py / session_io.py # Session model + .avv JSON + `<session>_avv_sync/` sidecars (schema v15: plot mode, pins, reprojection, props, blinkers)
│   │   ├── session_time.py / trials.py # declared session zero, multi-part placement, gap/TimeWarp math
│   │   ├── source.py / analyzer_api.py # Plugin API v2 ABCs (`TimeSeriesSource`, `VideoSource`, `ImagingSource`, `SessionSource`, `VideoAnalyzerPlugin`)
│   │   ├── pyramid.py                # NaN/gap-aware min-max pyramid build + query (D-009)
│   │   ├── channel_store.py / columns.py # percent-encoded channel stems, in-place arrays, RegularTimes (D-216)
│   │   ├── cache.py / cache_store.py / cache_leases.py / cache_process_lock.py # per-user cache & cross-process leases (D-160, D-230)
│   │   ├── artifacts.py / artifact_io.py / artifact_provenance.py / annotation_io.py # atomic authored/export publication (D-197)
│   │   ├── sidecar_names.py          # sidecar naming beside a source: `pose.csv` -> `pose_csv_avialfix.csv`
│   │   ├── registry.py / plugin_check.py # plugin discovery + `avialsync plugin-check` validation
│   │   ├── inspection.py / messages.py # ImportReport, IntegrityFlags, SourceInspection, recorded Messages
│   │   ├── sync.py / alignment.py / triggers.py / landmark_alignment.py # evidence-based TTL/strobe/landmark fitting (D-108, D-201)
│   │   ├── pose.py / pose_header.py / calibration.py / skeleton.py # 2D/3D pose schema, camera projection, bone inference
│   │   ├── point_edits.py / identity_*.py / edit_program.py / edit_cache.py # hand edits, identity swaps, derived cache
│   │   ├── pose_export.py / dlc_export.py / reprojection_selection.py / reprojected_pose_export.py # corrected, retraining & `*_reprojected.csv` exports (D-255)
│   │   ├── wheel*.py / physical_props.py / arena_props.py / belt_rollers.py / prop_file.py / prop_context.py # wheel, ladder, belt, ball & arena models + v3 `_prop.toml` (D-245, D-264)
│   │   ├── optical_prop_kinematics.py / visual_operant_detectors.py / prop_animal_interactions.py # encoder-free optical kinematics, operant TTLs & animal-prop distances (D-264)
│   │   ├── rois.py / roi_calibration.py / physical_animal_form.py / physical_pose_export.py / classical_csv_writer.py # `<video>_avialroi.toml` ROIs & click calibration, physical body form & `*_physical_3d.csv` export (D-263, D-266)
│   │   ├── prop_tracking_selection.py / prop_tracking_eval.py / prop_tracking_kinematics.py / prop_tracking_export.py # 3D/2D prop CSV & derived kinematics (D-256, D-262)
│   │   ├── channel_reader.py         # MappedChannelReader (master-clock view) + ChannelKey identity (D-045)
│   │   └── errors.py                 # typed exceptions (NonMonotonicTimeError, ...)
│   ├── loaders/                      # built-in plugins (use ONLY the public core API)
│   │   ├── csv_loader.py             # polars; chunked ingest (D-005); tz/anchor/sentinel config
│   │   ├── video_standard.py / camera_timing.py # PyAV metadata, mmap-cached PTS, and sidecar frame-timing auto-alignment (D-258)
│   │   ├── imaging_loader.py         # HDF5ImagingLoader + TIFFImagingLoader (OME-TIFF, ScanImage) (D-190)
│   │   ├── tracking_loader.py        # DeepLabCut / LightningPose CSV; single- & multi-animal headers
│   │   ├── neo_loader.py             # Neo electrophysiology; OpenEphys/NCS/NIX; in-place binary layouts
│   │   ├── nwb_*.py                  # NWB 1.x/2.x HDF5, Zarr v2/v3, DANDI streaming, 2P stacks & ROI grids (D-188)
│   │   ├── vicon_*.py                # Vicon C3D + XCP camera projection + multi-trial session scanner
│   │   ├── open_ephys_*.py           # Open Ephys record-node session, sidecar-timed cameras, messages
│   │   ├── aol_*.py                  # AOL camera/pose/encoder/extraction + 2P ribbon-scan trial pairing
│   │   ├── joined_parts.py           # multi-trial JoinedVideoSource & JoinedTimeSeriesSource
│   │   └── trigger_csv.py            # standalone TTL/strobe/trigger evidence reader
│   ├── analyzers/                    # built-in headless VideoAnalyzerPlugin implementations (no Qt, no OpenCV)
│   │   └── particle_tracker/         # zero-AI `ClassicalParticleTrackerPlugin`: backgrounds, state-space/IMM/SMC, 3D & 4-stage de-cabling (D-265)
│   ├── engine/                       # playback machinery (imports core + av, no widgets)
│   │   ├── pyav_reader.py            # headless exact-frame reader: pts table, seek, LRU cache, `iter_frames` streaming (D-075, D-263)
│   │   ├── imaging_reader.py         # off-thread ImagingSource plane reader + LRU cache + levels/averaging
│   │   ├── display_pipeline.py       # off-thread high-bit-depth LUT windowing before 8-bit conversion (D-093)
│   │   ├── player.py                 # clock→pane fanout; owns the clock, so no drift correction (D-075)
│   │   ├── seeker.py                 # parallel exact seeks across panes
│   │   ├── importer.py / in_place_import.py / import_preview_worker.py # QThread workers: preview, chunked/in-place cache + pyramid
│   │   ├── plot_page_worker.py       # cancellable bounded pyramid page preparation off the UI thread
│   │   ├── segmented_media.py        # multi-trial JoinedVideoSource segment reader (`*.segments.json`)
│   │   ├── snapshot.py               # composed multi-camera + 3D + imaging + full-stack snapshot figure
│   │   ├── export.py                 # data slice (CSV/Parquet), video clip trim, region stats
│   │   ├── stimulus_grid_export.py / blinker_render.py # event/annotation multi-camera MP4 grid encoder & worker-safe blinker circles (D-257)
│   │   ├── changes_export_worker.py / reprojected_pose_job.py / prop_tracking_job.py / physical_pose_job.py # Export Changes jobs (annotations, pose, retraining, reprojection, props, physical mapped pose)
│   │   ├── analyzer_worker.py / optical_prop_worker.py # off-thread VideoAnalyzerPlugin & optical-prop/operant execution (D-263, D-264)
│   │   ├── prop_file_worker.py / identity_worker.py / artifact_write_worker.py # sidecar & edited-cache background workers
│   │   ├── proxy.py                  # in-process PyAV short-GOP proxies + prepare() conversion flow (D-075)
│   │   ├── sync_worker.py            # chunked event extraction and deterministic fitting (D-026)
│   │   ├── drop_worker.py            # off-thread drop classification; format-neutral, defers folders to SessionSource (D-068)
│   │   ├── session_worker.py         # off-thread .avv save/load
│   │   ├── export_worker.py          # off-thread region stats, data slice, clip, snapshot jobs
│   │   └── video_worker.py / imaging_probe.py / trigger_worker.py # off-thread media, imaging & trigger probes
│   ├── runtime.py                    # bundled/env media-tool discovery; no_window_kwargs (V-14)
│   ├── ui/                           # PySide6 widgets only; no business logic
│   │   ├── main_window.py            # composition, real Qt receivers and controller wiring; live actions own command identity
│   │   ├── controllers/              # MainWindow behaviour, functions taking the window (D-066, D-148, D-248)
│   │   │   ├── alignment_controller.py       # frame nudges, alignment badges, trigger evidence, the sync wizard
│   │   │   ├── appearance.py                 # window title + modified marker, theme and font-size menus
│   │   │   ├── artifact_write_controller.py  # coalesced authored-file writes as visible jobs
│   │   │   ├── cache_controller.py           # File → Cache: delete, trim, show derived entries
│   │   │   ├── calibration_controller.py     # rig calibration: find, import, fit, project
│   │   │   ├── changes_export_controller.py  # Export Changes: the user's own work, one channel out
│   │   │   ├── corrections_controller.py     # persist hand corrections: sidecar first, session fallback
│   │   │   ├── custom_marker_controller.py   # Add 3D Marker: name, click in each camera, triangulate
│   │   │   ├── drop_controller.py            # drag/drop intake, drop scan, capability-resolved candidate routing
│   │   │   ├── export_controller.py          # snapshot, data slice, video clip, A/B region stats
│   │   │   ├── gap_view.py                   # per-stream gaps between a session's parts; collapsed view (D-218)
│   │   │   ├── identity_controller.py        # accepted identity flips: persisted, materialised into cache
│   │   │   ├── identity_review.py            # Fix Identities dock: wiring, apply/remove, braid jobs, lane
│   │   │   ├── identity_view.py              # what the Fix Identities panel shows and what gestures become
│   │   │   ├── import_controller.py          # time-series import queue + pose routing to overlay/3D (D-046)
│   │   │   ├── pairing_controller.py         # find, review, accept a recording's partner
│   │   │   ├── plugin_controller.py          # plugins folder, reload, enable/disable
│   │   │   ├── point_edit_controller.py      # Fix Tracker mode, drags as commands, revisit/restore a correction
│   │   │   ├── proxy_controller.py           # proxy generation for the selected camera as a registered job
│   │   │   ├── relink_controller.py          # move a restored session onto relocated files
│   │   │   ├── session_controller.py         # .avv save/load/restore, QSettings geometry, autosave, recent files
│   │   │   ├── sources_controller.py         # source removal, re-mapping, visibility, focused camera
│   │   │   ├── timebase.py                   # master zero, per-source placement offsets, time display mode
│   │   │   ├── video_controller.py           # bounded concurrent PyAV probes; serialized pane build (D-040)
│   │   │   ├── wheel_*.py                    # wheel placement, display, edits, generation, rotation, state
│   │   │   ├── window_feedback.py            # feedback presentation from supplied widgets (D-232)
│   │   │   ├── window_shortcuts.py           # keyboard actions and focus policy (D-232)
│   │   │   ├── workspace_layout.py           # workspace assembly and proportions (D-232)
│   │   │   └── *_state.py, rig_paths.py      # typed transient state and narrow contexts (D-148)
│   │   ├── menus/                    # File/Edit/Align/View/Help builders + the video pane context menu
│   │   ├── feedback/                 # sole modal/status surface (`error_presenter`, `notifications`, `jobs_panel`, `text_dialog`, `cache_indicator`)
│   │   ├── job_manager.py / undo_adapter.py / overlay_registry.py / app_settings.py # job owner, QUndoStack bridge, overlay authority, sandboxed QSettings
│   │   ├── window_wiring.py          # construction-time signal wiring, in its original order
│   │   ├── video_pane.py             # decode→blit; ONE path on all OSes (D-075 removed the per-OS split)
│   │   ├── video_timing.py           # timestamp rates, OSD text, frame lookup/step behavior
│   │   ├── video_overlay.py          # transparent overlay; multi-source 2D pose tracks + legend (D-046)
│   │   ├── pose_overlay_extras.py    # 2D/reprojected skeletons, trails, low-confidence rings, 3x loupe & epipolar guides (D-251, D-255, D-260)
│   │   ├── pose_suspects.py          # off-thread low-confidence / jump-spike suspect frame scanner (D-251)
│   │   ├── reprojection_markers_dialog.py / reprojected_pose_export.py # per-camera reprojection marker picker & CSV export UI (D-255)
│   │   ├── props_app.py / props_panel.py / wheel_tab.py / arena_prop_controls.py / optical_prop_controls.py # Props inspector (wheel, ladder, belt, ball, arena & optical tools; D-162–D-166, D-264)
│   │   ├── roi_tool.py / roi_dialog.py / roi_calibration_dialog.py / physical_pose_dialog.py # `<video>_avialroi.toml` ROIs, click physical calibration & mapped animal body form (D-263, D-266)
│   │   ├── analyzer_host.py / analyzer_dialog.py / plugin_overlay_painter.py # `Edit → Run Video Tracker / Analyzer…` & dynamic plugin overlays (D-263)
│   │   ├── prop_tracking_dialog.py / prop_tracking_export.py / prop_tracking_channels.py # prop 3D/2D tracking picker, export & derived channels (D-256, D-262)
│   │   ├── camera_timing_dialog.py / camera_timing_apply.py # Align → Align Camera Frame Timings… dialog & undoable timing switcher (D-258)
│   │   ├── stimulus_blinker.py / annotation_grid_export.py # camera.stimulus_blinker channel pickers & Export Annotation Grid… (D-257)
│   │   ├── demo_splash.py / demo_splash_canvas.py / demo_splash_layout.py # non-modal Demo Mode annotated workspace guide popup (D-259)
│   │   ├── identity_panel.py / changes_panel.py / message_panel.py / export_dialog.py # Fix Identities, Edits, Log, Export Changes UI
│   │   ├── video_grid.py             # dynamic N columns, labels, no-footage state (D-010), fullscreen, tile reorder
│   │   ├── panel_detachment.py       # detach 3D, Imaging, cameras & pop-out Inspector pages across displays (D-249)
│   │   ├── plot_pane.py              # pyramid-fed pyqtgraph rows, playhead, channel tree/groups (§5c); measure markers
│   │   ├── plot_row.py               # one channel row's plot/curve/close-control construction
│   │   ├── plot_sweep.py             # shared continuous window control + deterministic sweep state
│   │   ├── plot_header.py            # page label, Time span, Stacked/Grouped/Overlaid/Heatmap mode, Fit Y, Reset Plots strip
│   │   ├── plot_canvas_nav.py        # cursor-anchored Ctrl+wheel zoom and Shift/middle-drag horizontal pan (D-252)
│   │   ├── plot_crosshair.py         # synchronized hover crosshair + inline value & A-B delta callouts (D-252)
│   │   ├── plot_modes.py             # Stacked / Grouped / Overlaid / Viridis Heatmap modes + sticky top row pinning (D-252, D-254)
│   │   ├── plot_interactions.py      # plot context actions, measurement, annotation, gap state
│   │   ├── plot_overlays.py          # bounded page-local overlay drawing + draggable marker handles
│   │   ├── tracking_3d_pane.py       # cache-backed current-pose projection; orbit/zoom (D-041); head-up axis (D-046)
│   │   ├── imaging_pane.py           # 2P / ROI-grid plane viewer below 3D view; perceptual LUTs, clipping, pixel readout
│   │   ├── roi_linking.py            # bidirectional 2P ROI footprint <-> plotted trace highlight & scroll (D-253)
│   │   ├── inspector_dock.py         # movable/floatable Inspector QDockWidget + 6-page InspectorNav rail
│   │   ├── pane_proportions.py       # panes keep their share of the window on resize; minimum-aware allocator
│   │   ├── transport.py              # master seek bar, J/K/L shuttle, draggable markers, A/B loop; Data Streams above
│   │   ├── ethogram_bar.py           # configurable 1-9 point/bout behavioral coding & marker jump helpers (D-250)
│   │   ├── view_toolbar.py           # video/pose action strip below cameras (Grid View, Flag, Pan, Fix Tracker, 3D Marker, Snapshot…)
│   │   ├── import_wizard.py          # timestamp col/format/tz/unit/sentinel preview dialog
│   │   ├── sync_wizard.py            # non-modal evidence selection, residual preview, explicit acceptance (D-026)
│   │   ├── sidebar.py / source_card.py # Sources page: Open Files, filter, per-source Timing (offset + drift) & badges
│   │   ├── offsets_panel.py          # unused stub — offset/drift live on each source card's Timing disclosure
│   │   ├── recent_files.py           # recent-session list in QSettings — kept out of core/ (rule 2)
│   │   ├── annotations.py            # point/range markers store + ChangesPanel integration
│   │   ├── readout_panel.py          # Values page: sample-at-or-before t_master + units + camera frames + Δ section
│   │   ├── source_properties.py      # VideoPropertiesPanel + SensorPropertiesPanel — collapsible detail (D-020)
│   │   ├── import_report.py          # ImportReportDialog — scrollable import stats + "Copy as text" (D-020)
│   │   ├── time_format.py            # TimeDisplayMode enum + format_time(t, mode, t_epoch) helper (D-020)
│   │   ├── relink_dialog.py          # missing session files → browse/search (§5)
│   │   ├── shortcuts_dialog.py       # rebindable keyboard shortcuts dialog (F1 / ? key)
│   │   ├── diagnostics.py            # startup probes: decoder/disk (D-075 dropped the libmpv probe+guide)
│   │   ├── theme.py                  # QPalette + QStyleHints system/dark/light appearance; sole colour authority (D-106)
│   │   ├── plot_theme.py             # applies the live palette to pyqtgraph canvases (D-106)
│   │   └── splitter.py               # pane splitter whose boundary is drawn end to end (D-106)
│   └── resources/                    # packaged app icon (`avialsync.png`) and wheel-bundled `CITATION.cff`
│
├── tools/
│   ├── make_fixtures.py              # ground-truth generator: frame-strip videos, 50 kHz signals,
│   │                                 #   ALL edge-case variants (TESTING §7); deterministic, CI-run (needs ffmpeg)
│   ├── check_coverage.py             # CI coverage gate (>= 80 % overall, 100 % core/ lines + branches)
│   ├── certify_engineering.py        # isolated multi-process 1 GB / 3-cam / 128-row local benchmark harness
│   ├── prepare_release.py            # atomic version bump, build check, annotated tag & push helper
│   ├── launch_demo.py                # convenience wrapper delegating to `avialsync demo`
│   └── generate_*_screenshots.py     # reproducible Sphinx screenshot & demo-clip generators (`screenshot_kit.py`)
│
├── tests/                            # mirrors src/ layout
│   ├── conftest.py                   # offscreen Qt, fixture paths, qtbot helpers
│   ├── util_framestrip.py            # numpy decoder for burned frame indices (+ its own test)
│   ├── test_core_*.py                # timeline / pyramid / cache / session / registry units
│   ├── test_loaders_*.py             # CSV pathologies, video metadata, chunked ingest
│   ├── test_headless_core.py        # guard: core imports without PySide6
│   ├── test_sync_golden.py           # THE sacred end-to-end time-correctness suite
│   ├── test_ui_*.py                  # pytest-qt widget/flow/error-path tests
│   ├── benchmarks/                   # bench_pyramid / cursor / plot / seek / import (budget gates)
│   └── fixtures/                     # GENERATED by make_fixtures.py — gitignored, never committed
│
├── packaging/                        # everything release.yml calls — PyAV wheels carry FFmpeg (no staged media; D-075)
│   ├── avialsync.spec                # PyInstaller one-DIR spec (all OSes; macOS also builds `AvialSync.app`)
│   ├── build_bundle.py               # runs PyInstaller cleanly over `avialsync.spec`
│   ├── smoke_test.py                 # bounded bundle startup (`--demo`, `--qt-platform xcb`, drop-in plugins)
│   ├── conda/meta.yaml               # conda-forge `noarch: python` recipe
│   ├── windows/
│   │   ├── avialsync.iss             # Inno Setup → AvialSync-Setup.exe (per-user `PrivilegesRequired=lowest`)
│   │   └── sign.ps1                  # conditional Authenticode signing (D-016)
│   ├── macos/
│   │   ├── make_dmg.sh               # arm64 AvialSync.dmg
│   │   └── sign_notarize.sh          # conditional codesign + notarization + stapling (D-016)
│   └── linux/
│       └── make_appimage.sh          # AvialSync.AppImage
│
├── examples/
│   ├── data/                         # user-provided sample footage and sensor/tracking data for manual testing
│   ├── plugins/                      # installable `avialsync-plugin-example` & `avialsync-plugin-particle-tracker` package templates
│   └── plugin_tutorials/             # single-file `~/.avialsync/plugins/` drop-in plugin example
│
├── docs/                             # Sphinx + MyST + Furo site → Read the Docs (`.readthedocs.yaml`)
│   ├── conf.py  index.rst
│   ├── install.md  quickstart.md  formats.md  troubleshooting.md  plugin-guide.md  licensing.md  changelog.md
│   └── user-guide/  tutorials/  plugins/  formats/  technical/
│
└── .github/
    ├── workflows/
    │   ├── ci.yml                    # push/PR correctness: concurrent lint/types, 6 native tests, docs; pinned deps + coverage
    │   └── release.yml               # tag → installers + PyPI, all-or-nothing (D-012)
    └── ISSUE_TEMPLATE/  PULL_REQUEST_TEMPLATE.md
```

Placement rules (binding): user-visible deliverable code only under `src/avialsync/`;
anything CI executes but users never install under `packaging/` or `tools/`; generated
artifacts (`tests/fixtures/`, `dist/`) never committed; agent/planning docs stay
flat at repo root so every model finds them without searching. Dependency direction:
`ui → engine → core` and `loaders → core`; never the reverse, and `core` imports nothing above it.

## 2. Runtime dataflow

```
            ┌────────────── MasterClock (core) ─────────────┐
   QTimer→tick (perf_counter delta)                         │ subscribe(t)
            │                                               ▼
            ▼                                   ┌─────────────────────┐
  PlaybackEngine (engine/player.py)             │ UI observers        │
   for each VideoPane / ImagingPane:            │  transport readout  │
     t_src = TimeMap.to_source(t)               │  plot playhead line │
     exact frame index: last pts <= t_src       │  readout & 3D pose  │
   scrub: coalesced in-flight exact seeks,      └─────────────────────┘
          snap to accepted trigger on release
```

Time series never keep an independent playback clock. Plots render pyramid-decimated data for one
shared fixed-duration page selected from `t_master`. Ordinary master-clock ticks move only the
playhead and cheap presentation clip/gap; they do not query the pyramid or rebuild curve data.
Paused/scrubbed **Review** shows the complete selected page; live **Scope** clears and restarts at
the left edge of each page and is the sole live presentation exposed in the UI since D-057 (while
`plot_sweep.py` retains unit-tested `Sweep` state internals). At a deterministic page boundary,
plots load the next bounded slice, and the full cursor path remains within the ≤ 2 ms budget (D-044).
The 3D tracking view follows the same rule: it recognizes complete `name_x`, `name_y`, `name_z`
channel triplets already imported through a `TimeSeriesSource`, samples only the nearest mmap-backed
cache row at `t_master`, and paints only the current pose. Coordinates sharing one source reuse one
timestamp lookup. It never sends a full trajectory to a widget, never creates an independent timer,
and never infers skeleton connectivity from names. The video grid and 3D view share a native
side-by-side splitter whose geometry is a local QSettings preference (D-041).

### 2b. Timeline Evidence overview (D-027)

The full-width lanes above the master seek row form a **Data Streams** view, not an unlabeled
decoration. It gives visual-inspection users a concise account of what exists on the shared master
timeline without replacing the plot, sidebar, or synchronization wizard.

```
Data Streams               [Hide]
source labels │ ━ video / imaging / data spans (plus Trials lane when segmented)
Sync / TTL     │ accepted paired-event ticks only
Data gaps      │ imported discontinuities only
Identity       │ accepted swap markers and candidate crossings
Log            │ timed rig messages
Annotations    │ point and range markers only
Navigator      │ full-session overview · visible-window rectangle · playhead
═══════════ drawn splitter handle (full width) ═══════════
playhead controls · time ───── master seek bar ───── end · A/B ([ ] ×) · Speed [selector]
status bar     │ activity & cancel · notifications · Cache: … [⋯] · Tasks
```

**Presentation contract:**

- The title is exactly **Data Streams**, with **Hide** above its lanes. Playback **Loop** (Set In /
  Set Out / Clear Loop) and **Speed** sit in the transport bar beside the master scrubber, and
  application activity, notifications, **Cache**, and **Tasks** sit in the bottom status surface
  (D-170). **Grid View**, **Flag Frame**, **Pan Videos**, **Fix Tracker**, **Add 3D Marker**,
  **Tracking points**, **Show Original Tracking**, **Snapshot**, **Fit All Videos**, and
  **Fullscreen** sit in the toolbar directly below the videos,
  and **Reset Plots** is the plot header's face of the **View → Reset Plots** `QAction`. Each visible lane has a text label and an accessible name;
  colour is supporting information, never the only meaning. Do not print a long inline list of all
  source names in the header.
- Lanes are conditional: do not show Sync / TTL until accepted synchronization evidence exists, or
  Gaps / Annotations until those objects exist. Coverage remains visible whenever sources are loaded.
- A fixed source-label gutter keeps every source name clear of the timeline. Coverage is clipped to
  the timeline area to its right: a source spanning negative master time begins at that common edge,
  while a later source remains blank until its actual start. An event
  hover/focus card reports type, source(s), master timestamp, and, for accepted sync evidence, the
  match/provenance identity. Clicking any location seeks the master clock; it never changes a mapping.
- Video panes must use the same mapped source bounds as their coverage rows: an out-of-range pane is
  paused and shows **No Footage**, never its last decoded frame.
- The full-session navigator adds one draggable visible-window rectangle. Its position follows the
  current shared plot page and its width follows the one shared plot duration. Dragging seeks through
  the existing approximate/coalesced path with one exact release while preserving playhead phase
  within the page. Rectangle width is display-only and has no separate duration state. This is the
  only horizontal plot navigation surface; rows never gain individual scrollbars or X ranges.
- Vertical splitter handles, matching the video/plot boundary, distinguish plots from Data
  Streams and Data Streams from the seek/transport section. They are real `QSplitter` handles with
  native metrics and drag behaviour; only their *painting* is ours — a palette-derived rule across
  the whole boundary rather than the style's ~16 px centre grip (D-106). Those handles resize the overview; a
  collapse button preserves a minimal title row. Expanded/collapsed state is a QSettings view preference,
  not scientific session data.
- The view consumes existing UI-side inspection/synchronization/annotation state. `core/` stays
  headless and owns no colours, widget geometry, or tooltip strings.
- Rendering is bounded: coverage is precomputed spans, and dense event sequences are bucketed to
  display pixels before paint. Master-clock ticks may move only the playhead; they must not scan all
  events. The cursor-path budget remains ≤2 ms.

This view is explanatory evidence, not analysis: it must faithfully surface accepted provenance and
raw import facts, and it must never infer synchronization or hide rejected/ambiguous evidence.

### 2a. Synchronization dataflow (D-026)

```
Plugin/raw signal → chunked TTL edge extraction or native event timestamps
       → deterministic matcher and affine TimeMap proposal
       → residual/confidence preview in Sync Wizard
       → explicit user acceptance → persisted provenance in .avv
```

The raw recordings are never resampled, rewritten, or altered. The accepted result only changes the
source-to-master `TimeMap`. Event extraction and fitting run off the UI thread; preview data is
bounded and decimated where needed. Exact index acceptance makes the first active exact mapping the
reference frame clock: exact scrub release, pause, and stepping snap to its accepted trigger times,
while every pane receives its own mapped presentation timestamp and resolves the frame containing it
(`pts <= t_src`, D-075 — no rate PLL or drift tolerance). The workflow supports a common
periodic clock, camera frame triggers, or sparse experimental pulses, while lab-specific event
encodings remain plugins.

The D-241 review uses scrollable contextual controls with a fixed acceptance footer and tabbed
evidence. Explicit visual correspondence is fitted separately from automatic event matching;
one/two pairs are applicable but unvalidated. Imaging shares the same acceptance path. Manual
`TimeMap.adjust_mapping` composes scalar corrections before immutable exact evidence, while
explicit calibration replacement retains `set_mapping`. Dependency invalidation, revision checks
and live-clock checks prevent stale claims and stale acceptance. Atomic JSON reports run on
registered workers and distinguish timestamp checks from unmeasured physical latency.

## 3. Threading model

- UI thread: Qt event loop only.
- Decode: one worker thread per pane (3–4 panes). PyAV releases the GIL inside libavcodec, so panes
  decode genuinely in parallel — measured 1679 fps aggregate across three 1440×1080 streams
  against the ~180 fps needed to feed them (D-075).
- Import worker: QThread per import job (parse → cache → pyramid), progress via signals, cancellable.
- Seeker: fans a target time out to every pane. Each pane resolves it to a frame index and serves
  it from its cache or decodes it. Render and OSD callbacks retain only the latest pending UI
  update, so a slow paint cannot create an unbounded Qt event backlog.
- Proxy generation: registered worker, in-process PyAV encode, progress and cancellation.

### Background-job ownership (D-107)

**One registry.** Every background job is started through `MainWindow._run_job`, which delegates to
`ui/job_manager.py`. That registration is not bookkeeping — it is what gives a job its label in the
Tasks panel, its entry in the stall watchdog that distinguishes "slow" from "stuck", and its
orderly abandonment when the window closes so that a wedged worker on a network share can never
hold the application open.

`JobManager.start` owns the `QThread`, connects `started → run`, quits the thread on
`finished`/`error`/`cancelled`, and forwards `progress`/`finished`/`error` to the watchdog. Callers
connect their own result signals inside the `configure` callback, which runs **before** the thread
starts; connecting after `_run_job` returns is a race a fast worker wins, and the user is then never
told the job finished.

Four files construct a `QThread` directly, each for a stated reason, and
`tests/test_feedback_surface.py` (`_UNMANAGED_THREAD_FILES`) fails on any other:

| File | Why it is not a job |
|---|---|
| `ui/video_pane.py` | A per-pane decode thread, created with the pane and living as long as it. It has no completion to report; `VideoGrid.shutdown()` stops it, in the order the D-062 notes in that file pin. |
| `ui/imaging_pane.py` | The 2P imaging pane's persistent plane-reader thread (`ImagingReadWorker`), living with the pane and stopped in `ImagingPane.shutdown()`. |
| `demo.py` | Demo synthesis (`DemoLaunch`), owned by its progress dialog with explicit cancel/shutdown/abandon guards. |
| `ui/job_manager.py` | `JobManager` itself — the single owner that constructs and manages every registered worker `QThread`. |

**One feedback surface.** `ui/feedback/` is the only package allowed to raise something modal, and
`QMessageBox` is banned from `src/` outside it. What reports what:

- **Activity area** (`feedback/activity_bar.py`) — the job in front of the user right now, with an
  ETA and Cancel.
- **Tasks panel** (`feedback/jobs_panel.py`) — everything `JobManager` owns, refreshed on both
  branches of `_on_jobs_changed`, including the branch where nothing is running (otherwise the last
  job to finish stays listed until the next one starts).
- **Notification strip** (`feedback/notifications.py`) — outcomes, queued. One message shows and the
  rest wait: a sticky message is never displaced, and a transient success never holds up a failure.
  The recovery offer lives here and is posted from exactly one call site, which is why losing a
  message to an unconditional replace was losing the user's route back to unsaved work.
- **Error presenter** (`feedback/error_presenter.py`) — typed exceptions from `core/errors.py`
  become title, plain-language cause, and named recovery actions, with the raw text behind "Show
  details".
- **Text dialog** (`feedback/text_dialog.py`) — the one modal for text the user asked to see:
  Show details, Diagnostics, About, the citation. Scrolls, selects, copies.

**Action availability** is derived, not asserted. `MainWindow._require` pairs a `QAction` with the
question that answers whether it can run and the reason it cannot; `_refresh_action_availability`
re-answers all of them on the events that change what is loaded, and again on `aboutToShow`, so a
command reached by shortcut or through the command palette is as correctly enabled as one reached
by opening its menu. The reason becomes the tooltip while the action is greyed — greying alone
moves the dead end earlier rather than removing it.

### Appearance boundary

`ui/theme.py` is the single authority for what a colour *means*: Qt palette roles, the
operating-system accent, the application font scale, and every derived colour the palette has no
role for — evidence lanes, severities, categorical markers, the plot canvas and playhead, and the
achromatic structure (`neutral_on_canvas`, `separator_color`) that rules, outlines and boundaries
are drawn from. It imports no pyqtgraph. Two modules apply what it decides: `ui/plot_theme.py` to
live pyqtgraph objects, and `ui/splitter.py` to pane boundaries (D-106).

Theme changes must preserve the platform widget style and all interaction state:
seek-slider geometry/value/semantics, splitter and scrollbar behavior, plot range/follow state,
playback, shortcuts, and view layout. Application-level QSS is prohibited for theme controls
because it replaces native style metrics. `QStyleHints.setColorScheme()` is the one sanctioned
exception: it asks the *same* style to render in the other scheme rather than wrapping it, and is
what carries native-drawn chrome — scrollbars, check indicators, combo popups, the window frame —
that palette roles alone never reach.

Custom-painted views read colours from the active palette and never infer or reset state from a
palette change. Three kinds of surface do not hear a palette change at all and must be moved
explicitly: pyqtgraph canvases (config options are read once, at construction), graphics items
holding a pen, and any widget carrying a stylesheet — including one that sets only a font weight,
which silently pins its text colour. See HANDOUT.md "Four ways a theme change silently fails to
arrive".

### Playback ownership and proof of exact frames

`VideoPane` is the ownership boundary for its decoder. The pane holds a pts table for its file and
resolves master time to a frame through `core/video_timing.py::frame_index_at` — **the last frame
with `pts <= t`**, the frame whose presentation interval contains `t`. That single call both
selects the frame and names it in the readout, so display and readout cannot disagree; the previous
design had two authorities (libmpv chose the pixels, the ffprobe table chose the number) and needed
`_frame_tolerance` and `_maybe_finish_seek` to reconcile them. Frame caches are keyed by integer
frame index, never by float time. See D-075; `tests/test_frame_identity.py` enforces it.

At window close, ownership unwinds explicitly: `MainWindow.closeEvent()` calls `Player.stop()`
before `VideoGrid.shutdown()`. This removes the precise master-tick timer, then closes every pane
and joins its decode thread before Qt tears down widgets.

The newest seek request id clears `is_seeking` only when its decoded frame
arrives; `time_pos` reports that frame's PTS. Golden tests decode the fixture
strip from the surface's retained image buffer. Local certification also grabs
the rendered widget, reverses its view transform and decodes the painted strip.
A stale image never counts as a completed exact seek.

During active playback, an unsettled or stalled decoder never stops `MasterClock`. That pane drops
frames and rejoins at the newest requested master time while plots, transport, readout, 3D, and
healthy videos continue from the authoritative clock. Unchecked panes remain loaded but are paused
and excluded from seek fanout; grid and fullscreen layout changes cannot override the stored
user visibility state.

Standard-video probing happens off the UI thread. Presentation timestamps are authoritative for
CFR/VFR classification even when container metadata declares CFR, and are stored once in the
content-hash-validated entry in the video's cache folder (D-160). Later opens mmap that timestamp index. The
video overlay reports nominal CFR, timestamp-derived VFR/measurement rates, codec, and file size;
annotations and stepping derive frame indices from the same timestamp array, never `time × fps`
when timestamp evidence exists.

### CI video boundary

Rendering is one path on all three platforms — decode to an image and blit (D-075 removed the
Linux `wid` / Windows-macOS render-context split, and with it the `vo=null` headless special case).
Hosted CI is deliberately displayless: global Qt `offscreen`. Decode is independent of the display
path, so CI exercises timeline, seek, decode, and exact-frame correctness on the same code the
desktop runs, without claiming to validate a compositor. CI must not force `qwindows` merely to
make a Windows runner behave like a desktop.

## 4. Plugin contract (API 2, D-220)

The original `TimeSeriesSource` and `VideoSource` contracts remain frozen.
`ImagingSource` is an independent random-access contract for time-indexed 2D planes
(D-190); its readers never enter the PyAV video pipeline. `read_frame(index, channel)`
returns one plane; its HDF5/TIFF built-ins read one hyperslab/page on the imaging pane's
reader thread (`engine/imaging_reader.py`), which also averages, windows and overlays
channels (`core/imaging_display.py`) under a byte-bounded raw-plane cache, while the
master clock chooses the presentation index exactly as it does for video.

```python
class TimeSeriesSource(ABC):
    @classmethod
    def can_open(cls, path: Path) -> float: ...  # 0..1 confidence
    def open(self, path: Path, config: dict) -> None: ...
    def channels(self) -> list[ChannelInfo]: ...  # name, unit, dtype, rate|irregular
    # CHUNKED INGEST (mandatory): cache/pyramid builder pulls incrementally so 50 GB files
    # and streaming sources work without loading everything into RAM.
    def read_chunks(self, ch: str) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """Yield (t, v) chunks in time order. Loader must SORT non-monotonic input or raise
        NonMonotonicTimeError (never yield unsorted silently). Duplicate timestamps: keep-last.
        NaN/inf pass through; sentinel codes (e.g. -9999) mapped to NaN only via explicit
        loader config, never guessed."""

    # A loader also names itself for the import dialog via display_name() and
    # display_aliases(); both have defaults, so no existing plugin changes.

    # BULK INGEST (OPTIONAL, NOT PART OF v1): a loader whose format is parsed in one pass —
    # a CSV, a tracking table — may additionally offer read_all_chunks. The importer detects
    # it by name (`getattr(loader, "read_all_chunks", None)`) and, when present, uses it
    # INSTEAD of calling read_chunks once per channel, so an 80-channel file is parsed once
    # rather than 80 times. It is not on this ABC and never will be: a plugin that omits it
    # is fully supported and takes the per-channel path. See D-067.
    def read_all_chunks(self) -> Iterator[dict[str, tuple[np.ndarray, np.ndarray]]]:
        """Yield {channel_name: (t, v)} per chunk, every channel aligned on the same rows.
        Same ordering, duplicate, NaN, and sentinel rules as read_chunks. Yielding channels
        the loader did not declare, or omitting declared ones, is a loader bug."""


class SessionSource(ABC):
    """OPTIONAL, NOT PART OF v1 (D-068). One directory that *is* a recording.

    Published under the `avialsync.sessions` entry-point group. Asked about a
    dropped folder before any per-file resolution runs; whichever scanner claims
    it decides what the folder contains. This is what lets one folder fan out
    into many sources with roles, which a folder-claiming ordinary loader cannot
    express. AOL is its first implementation, not a built-in special case.
    """

    @classmethod
    def can_open(cls, path: Path) -> float: ...  # directories; must be cheap

    def scan(self, path: Path, registry) -> SessionLayout:
        """Return SessionItem(path, loader, config) rows plus the settings that
        span them (anchor_epoch, camera_fps, skeleton). Session-wide settings are
        typed fields, never a synthetic item row. Runs off the UI thread."""

    def scan_together(self, paths, loaded, registry) -> tuple[SessionLayout, list[Path]] | None:
        """Optional (D-208): claim several dropped paths as one recording, or a
        drop onto what is loaded (`loaded`: SessionItems at their current
        epochs). Asked once per drop before per-path scanning; default None."""

    # Timestamp handling contract: loader must resolve timezone (naive input → user chooses
    # in import wizard, default UTC with a visible warning), handle DST-ambiguous local
    # times by refusing ambiguity silently (ask), and support time-of-day-only formats via
    # an anchor date config. Clock-resync jumps backwards → NonMonotonicTimeError with the
    # row number, plus an offered auto-fix (split into segments).


class VideoSource(ABC):
    @classmethod
    def can_open(cls, path: Path) -> float: ...
    def open(self, path: Path, config: dict) -> None: ...

    # CONVERSION HOOK: for sources FFmpeg can't decode directly (TIFF/PNG image sequences,
    # Phantom .cine, Photron, GenICam dumps, split multi-part files). First-class, not a hack.
    def needs_conversion(self) -> bool: ...
    def prepare(self, progress_cb: Callable[[float], None]) -> Path:
        """Produce a decodable file (PyAV proxy etc.), cancellable, cached in cache_root() (D-160)."""

    def media_path(self) -> Path: ...  # what the decoder actually opens (proxy-aware)
    def start_time(self) -> float | None:
        ...  # metadata guess ONLY; may be None
        # (very common) → defaults to offset 0,
        # user aligns manually; offset always wins

    def time_bounds(self) -> tuple[float, float]:
        ...
        # (metadata start, metadata start + duration), or (0, duration)
        # when the source has no UTC timestamp

    def frame_times(self) -> "np.ndarray | None":
        """Per-frame timestamps if the container has them. REQUIRED for correct stepping on
        VFR footage and dropped-frame recordings; if None, constant-fps stepping is used and
        the UI shows a 'nominal fps' badge. Frame stepping must always use the container's actual
        frame timestamps, never t += 1/fps arithmetic. This table is also what selects the
        displayed frame (D-075), so a wrong table is a wrong picture, not just a wrong label."""

    def fps(self) -> float:
        ...  # nominal; mixed fps across cameras is
        # normal (25/29.97/30) — never assumed equal

    def video_metadata(
        self,
    ) -> VideoMetadata: ...  # optional compatible extension; timestamp-derived timing evidence

    def label(self) -> str:
        ...  # UI ensures uniqueness (adds parent dir
        # when filenames collide)


class ImagingSource(ABC):
    @classmethod
    def can_open(cls, path: Path) -> float: ...
    def open(self, path: Path, config: dict) -> ImagingMetadata: ...
    def read_frame(self, index: int, channel: int = 0) -> np.ndarray:
        """Read one 2D plane on the imaging reader thread without materializing the stack."""

    def close(self) -> None: ...


class VideoAnalyzerPlugin(ABC):
    """Headless off-thread video tracker / analyzer (`avialsync.analyzers`, D-263)."""

    @classmethod
    def display_name(cls) -> str: ...
    @classmethod
    def overlay_layers(cls) -> tuple[OverlayLayerSpec, ...]: ...
    def analyze(self, context: AnalyzerContext, progress, is_cancelled) -> AnalyzerResult:
        """Stream frames via `PyAVReader.iter_frames`, emit CSV artifacts / overlays / Rule 8 prop proposals."""
```

**No-footage / no-data state (uniform rule):** every pane must render a defined state when
`t_master` maps outside a source's bounds — video pane shows a dimmed "no footage at this time"
placeholder (never last frame frozen, which misleads); plots show axis with no curve; readout
shows "—". Timeline bounds = union of all sources; a 4 h video + 10 min data is legal and the
overview strip shades each source's coverage span.

Discovery: Python entry points and drop-ins in `~/.avialsync/plugins/` (files, package folders,
`lib/`); highest `can_open` score wins; a tie is put to the user in the import review. Plugins
declare settings (`settings()`/`configure()`), pairing (`SessionLayout.pairing`, `find_partner`,
`partner_targets`) and trigger lines (`ChannelInfo.trigger`) through the same classes (D-220).

### Trigger and event evidence (D-026, Plugin API 2 / D-220)

The shipped workflow extracts pulses/edges from cached time-series channels or standalone trigger
files (**Align → Open Trigger Evidence…**, `loaders/trigger_csv.py`) and compares them with video,
imaging, or sensor timestamps. Loaders declare wiring semantics directly on `ChannelInfo.trigger`
(`frame_strobe`, `frame_trigger`, `sync_train`, `sparse_events`) and `ChannelInfo.trigger_for`
without adding a fifth plugin base class. The core performs no scientific analysis; a proposal
includes its paired event evidence, precision checks, and fit quality so the user inspects and
explicitly accepts it before any `TimeMap` changes.

Video acceptance is capability-based rather than suffix-based: files the bundled FFmpeg can decode
use the standard video path, while undecodable laboratory formats use a plugin's conversion hook.
Format-specific parsing is deliberately a plugin responsibility.

## 5. Session file (.avv, JSON, `version` field — current schema v15)

Stores: source lists (`videos`, `imaging`, `sensors`, `triggers`), per-source mappings (`offset`,
`drift_ms_per_hour`), `session_start_time`, `plot_view_mode`, `pinned_channels`, per-camera
`reprojection_markers`, `rois` and `roi_calibrations` (D-263, D-266), and `prop_tracking` feature/output selections (v15), channel visibility
overrides and persisted 2D/3D view transforms (v14–v15), per-tracker
`Show overlay` / `Show plot` (v11) and `show_original_tracker` (v12), overlay overrides and display
levels (v7), imaging import/display choices (v13), point-edit and identity-swap verification counts
(v8, v10), annotations, and—after an alignment is accepted—synchronization provenance (method,
evidence summary, precision verification, residuals, and exact mapping knots). Exact mappings up to
500 pairs are stored inline; larger accepted mappings live beside the session in
`<session>_avv_sync/` (`core/session.py`, D-160) so reopening never falls back to offset/drift.
Paths stored relative to session file when possible, absolute fallback.

Timeline Evidence splitter geometry/collapse is deliberately excluded from `.avv`: they are local
QSettings view preferences, so opening a collaborator's session does not unexpectedly alter their
workspace.

**Missing-file relink:** on load, any unresolved path opens a relink dialog (browse / search a
chosen folder by filename+size); session loads with unresolved sources placeholdered, never fails
wholesale. **Path hygiene:** subprocess-based fixture and packaging tools pass
argument lists, never shell strings; unicode + spaces on Windows are first-class
test cases. Application media operations use in-process PyAV.

## 5b. Cache invalidation key (updates D-004)

Key = (path, size, nanosecond mtime, loader_version, configuration, sampled content hash).
Files include the first, middle and last 64 KB; directory sources include each nested file's
relative path, size, nanosecond mtime and sampled content. Open Ephys stream entries also include
the recording root's `structure.oebin` key, since neo opens that root. The sampled content hash
catches common in-place rewrites with preserved metadata, though it is not a whole-file checksum.
A stale cache silently showing old data is a trust-destroying bug class — when in doubt, rebuild.
Multi-part recordings (one logical stream split across N files) are a loader concern: the loader
presents them as ONE source; the cache key covers all parts.

## 5c. Channel scaling (32+ channels)

Per-source plot rows stop scaling past ~8 channels. Rule: a source row plots up to N overlaid
channels with a legend; beyond that, channels are organized in a tree panel with
check-to-show and optional user-defined groups (each group = one row). Overlay vs stacked is a
per-row toggle. Sub-frame readout convention: the readout shows the last sample at or before
`t_master`, only inside source coverage and outside observed gaps. At 50 kHz there are about
1,667 samples per 30 fps video frame, so there is no single value belonging to a frame.

## 6. Packaging & shipping (D-012..D-017)

One release tag → `.github/workflows/release.yml` builds and publishes ALL of:

| Channel | Artifact | Media runtime | User steps |
|---|---|---|---|
| Windows installer | Inno Setup `AvialSync-Setup.exe` (one-DIR PyInstaller inside; never one-file — AV false positives) | in the PyAV/ffmpeg wheels | install → run |
| macOS | `AvialSync.dmg` (arm64 v1; Intel via pip) | in the wheels | drag → run (right-click-Open until signed, D-016) |
| Linux | `AvialSync.AppImage` | in the wheels | download → run |
| PyPI | wheel + sdist | in the wheels (D-075) | `pip install avialsync` → run |
| conda-forge | recipe (Phase 5) | pulled as conda deps | `conda install avialsync` → run |

**Every channel now ships its own decoder** — PyAV carries FFmpeg inside its wheel, so pip is no
longer the odd one out requiring a manual OS install. There is no libmpv probe, no guided install
dialog, and no `AVIALSYNC_MEDIA_ROOT` step (D-075 supersedes D-013). The app window ALWAYS opens;
capability problems degrade to dialogs, never tracebacks.

One prerequisite genuinely survives, and `docs/install.md` states it rather than omitting it: on
**Linux**, PySide6 needs system GL/xcb libraries (`libgl1`, `libxkbcommon`). Every normal Linux
desktop has them; minimal containers do not. This is Qt's floor, is unrelated to media, and no
packaging decision removes it. Windows and macOS have no equivalent.

GitHub Actions is the only release authority: the tag workflow builds every installer and the PyPI
wheel/sdist before either is published. The Linux AppImage tool URL and SHA256 are repository
configuration values, verified before use. PyPI uses GitHub OIDC trusted publishing; no developer
workstation token or upload is permitted. Signing/notarization steps exist in release.yml behind
`if: secrets present` (D-016).

Push/PR CI runs concurrent lint/type, warnings-as-errors documentation and the
full three-OS/two-interpreter correctness matrix. Linux/3.12 enforces 80% overall
and complete core line/branch coverage. Release quality retains those gates,
then builds distributions, smoke-tests the installed wheel and freezes every
installer. Linux also smoke-tests xcb on a real virtual display. A build alone
does not certify speed or publish a release. `SPECPATH` is `packaging/`, so the
spec derives the project root from it. Media binaries arrive through PyAV's
wheel and bundling hook; no separate media folder is staged. All Python installs
use the tested interpreter-specific runtime and isolated-build constraints.
