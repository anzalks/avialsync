# AvialSync — Model Handout

Desktop tool for scrubbing time-synchronized multi-camera video with dense time-series data on a single master timeline.  
**Stack:** Python 3.11–3.12, PySide6, PyAV (`av`), pyqtgraph, polars, numpy
**License:** AGPL-3.0-or-later, single licence — no dual licence, no CLA (D-076).  
**Env:** `conda run -n <env> <cmd>` — every command without exception (`avialsync` on this macOS checkout, `avialview` on some Windows checkouts; verify per `AGENTS.md`)

> **No phase is open.** Phases 0–9, Window Composition Stage A (`D-248`), and `0.1.14`–`0.1.19` (`D-268`, `D-269`) are delivered. Completed and parked plans (`WINDOW_COMPOSITION_PLAN.md`, `TRANSLATIONS_PLAN.md`, `MIGRATION_PYAV.md`, etc.) live in `archive/plans/` as record only; do not work from them.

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

## Current Status & Architectural Invariants

Full phase history and open items live in `BLUEPRINT.md`, release notes in `CHANGELOG.md`, and rationale in `DECISIONS.md`. Key active contracts across the codebase:

- **Two product laws (Phase 7, D-088 – D-090):**
  1. **Law 1 — never block, always inform:** opening a file is never refused or gated; no modal `"save your changes?"` before Open, drop, Open Recent, or quit (quitting writes an unconditional recovery snapshot). Document dirtiness (`[*]` title + undoable command bus in `core/document.py`) and data dirtiness (per-source quality badges) are distinct.
  2. **Law 2 — nothing is drawn over video that cannot be accounted for:** every overlay is registered in `ui/overlay_registry.py` with a checkbox in `View → Overlays` (and per-camera override in the pane context menu). Locked layers (`camera.no_footage`, `tracking.edit_handles`, `export.frame_number`) remain visible and greyed with an explanatory tooltip.
- **Feedback, jobs, and action identity (D-091, D-092, D-107):** all background work starts via `MainWindow._run_job` (`JobManager`); `QProgressDialog` is banned and `QMessageBox` is permitted only inside `ui/feedback/`. Every command's label, shortcut, and precondition (`MainWindow._require`) derive from its live `QAction`. Settings live in `core/settings_schema.py` and read through `ui/app_settings.py::app_settings()`.
- **Media, playback, and cache (D-075, D-160, D-216, D-230):** all video decoding, probing, proxy generation, clip trimming, stimulus-grid encoding, and `avialsync demo` synthesis run in-process via PyAV's bundled FFmpeg (`QImage` blit on every OS). Frame selection is `core/video_timing.py::frame_index_at` (last `pts <= t`). Derived pyramids/frame tables live only in the per-user cache (`core/cache.cache_root()`, coordinated across processes via `ProcessLease` and `GenerationPin`), never beside recordings; user-authored edits (`_avialfix.csv`, `_avialswap.csv`, `*_custom_markers.csv`, `pose-3d/<name>_prop.toml`) live beside data via `core/artifact_io.py`.
- **Plugin API v2 (D-220, D-263, D-265):** `TimeSeriesSource`, `VideoSource`, `ImagingSource`, `SessionSource`, and `VideoAnalyzerPlugin` (`_BUILTIN_LOADERS` / `_BUILTIN_SESSIONS` / `_BUILTIN_ANALYZERS`, `avialsync.loaders`, `avialsync.sessions`, and `avialsync.analyzers` entry points, plus `~/.avialsync/plugins/` drop-ins), with plugin settings, `scan_together()`, `find_partner()`, `ChannelInfo(trigger=...)`, sequential native-depth `PyAVReader.iter_frames()`, `_avialroi.toml` arena/multi-well/exclusion ROIs, dynamic `PluginFrameOverlay` registration, `Edit → Run Video Tracker / Analyzer…` (shipping built-in zero-AI `ClassicalParticleTrackerPlugin` in `analyzers/particle_tracker/`, plus third-party template `examples/plugins/avialsync-plugin-particle-tracker/`), `File → Plugins`, and `avialsync plugin-check`.
- **Evidence-based synchronization (D-108, D-201, D-241, D-242):** non-modal `SyncWizard` fits exact/piecewise/affine/shift/landmark mappings in master time from declared trigger kinds (`core/triggers.py`, `core/alignment.py`), checking match rate, ambiguity margin, and `with_precision` bounds before acceptance (`ui/sync_acceptance.py`). Session zero follows `core/session_time.py`; large exact arrays live in content-addressed `<session>_avv_sync/exact-sync-*.npz` sidecars (session schema **v15**).
- **Pose overlays, identity repair, and reprojection (D-141 – D-147, D-251, D-255):** routed 2D/3D pose sources carry independent `Show overlay` / `Show plot` toggles; `Fix Tracker` point edits and `Fix Identities` lane swaps compose through `core/edit_program.py` into fingerprinted `edited/` cache generations while leaving raw CSVs untouched. Calibrated 3D-to-2D reprojection supports independent `tracking.reprojection` (`+` crosses) and `tracking.reprojection_skeleton` (solo white or dual-mode dashed sky blue beside white 2D skeletons), undoable per-camera marker subsets (`core/reprojection_selection.py`, `Edit → Pick Reprojection Markers…`), and drop-in `*_reprojected.csv` export (`core/reprojected_pose_export.py`).
- **Physical props, ROI calibration & prop/pose exports (D-162 – D-166, D-227, D-238 – D-240, D-245, D-256, D-262, D-264, D-266):** wheels, horizontal ladders, two-roller/side-view belts, quaternion/visual balls, and behavioral arenas/apparatuses (`ArenaProp`) share `PropsApp` and self-contained v3 `_prop.toml` sidecars (`PROP_VERSION = 3` in `core/prop_file.py`, TOML-relative source paths, `PropFileWriteWorker` queue). Shared reference frames resolve at `window.clock.state.t`, whereas channel-bound motion samples at each camera's own presented frame timestamp. Accepted props evaluate frame-matched 3D (`*_prop_3d.csv`) and per-camera 2D (`*_prop_2d.csv`) trajectories and live derived kinematic channels (`core/prop_tracking_*.py`, `Edit → Pick Prop Tracking Features…`), while click-based ROI physical calibrations (`<video>_avialroi.toml`, `Edit → Calibrate Physical Space from ROI…`) map 2D/3D pose into physical coordinates, body-form morphometry, `tracking.physical_form` overlays, and `*_physical_3d.csv` exports (`Edit → Map Tracking to Physical Space…`), re-importable 1-to-1 via `AOLEksLoader` and `TrackingLoader`.
- **Window composition & visual-media dominance (D-148, D-248, D-268):** `ui/main_window.py` (~2,293 lines, ceiling 2,302, zero functions > 60 lines) delegates behaviour to `ui/controllers/` and `ui/menus/`, enforced by `tests/test_controller_boundaries.py`. `workspace_layout.py` (`splitter/proportions_v3`) enforces a `68:32` visual-media-dominant vertical split (rejecting stale saved `vertical[0] < 0.55` plot-heavy fractions), hides empty `video_column` when `Imaging` opens with zero videos (`sync_visual_media_layout`), and pairs with `VideoGrid.auto_enable_grid_for_multi_camera()` so `4+` cameras open in a `2 × 2` grid automatically.

### mypy is clean — keep it that way (V-07)
Both `mypy --strict src/avialsync/core` and `mypy src/avialsync` report **0 errors**, with no
`ignore_errors` override anywhere. The only suppression in `pyproject.toml` is
`ignore_missing_imports` for third-party packages that ship no stubs (`av`, `pyqtgraph`, `neo`,
`c3d`, `quantities`, `pyarrow`, `polars`, `xxhash`, `scipy`, `h5py`) — that silences the *absence of stubs*, not errors in our own code.

Do not add an `ignore_errors` block to make a change land. Removing the previous 11 uncovered two
real crashes: `_CameraRow.update()` shadowed `QWidget.update()` (so the widget could not be
repainted) and `SidebarPane` assigned a `QScrollArea` over `QWidget.scroll`. The handful of
`# type: ignore` comments in the tree each name a specific stub or typing limitation and say why —
`engine/snapshot.py`'s documents a PySide6 stub that contradicts the runtime. A bare `# type:
ignore`, or one added to land a change, is a rejected PR (`AGENTS.md`, coding standards).

---

## Module Map

| File | Responsibility | Key API |
|---|---|---|
| `core/timeline.py` | Single master clock — HEADLESS, no PySide6. Exact mappings interpolate by binary search: `np.interp` copies read-only arrays (D-201) | `MasterClock`, `TimeMap`, `ClockState`, `PreparedExactMapping` |
| `core/document.py`, `core/commands.py`, `ui/mutation_target.py`, `py.typed` | Headless undo/redo command bus (`SessionDocument`, dirty state preserved if `mark_clean` history entry is evicted or popped, `clear()` notifies dirty transitions), inverse-carrying session commands (including `ClearCameraOverlayOverridesCommand`), `WindowMutationTarget` adapter, and PEP 561 `py.typed` package marker (D-087) | `SessionDocument`, `DocumentCommand`, `ClearCameraOverlayOverridesCommand`, `WindowMutationTarget` |
| `core/session_time.py` | The session's declared zero, after NWB's `session_start_time`. A source carrying wall-clock time is **placed** against it through its own TimeMap — nothing is rewritten | `is_absolute()`, `reference_epoch()`, `rebase_offset()`, `ABSOLUTE_EPOCH_FLOOR` |
| `core/pyramid.py` | Decimation pyramid (1×/16×/256×/4096×). A reader's level cache is locked, so a plot row's reader can also serve the page worker and `reopen` never caches a replaced generation | `PyramidReader`, `PyramidBuilder` |
| `core/cache.py` | Binary cache in one per-user folder, content-hash key; entry naming and its `source.json` ownership record (D-160) | `CacheManager`, `cache_root()`, `cache_dir_for()` |
| `core/cache_leases.py` | Process-local reader pins shared by cache replacement, pruning, and removal (D-200) | `GenerationPin`, `pin_reader_directory()`, `cache_entry_pinned()` |
| `core/cache_store.py` | The only code that deletes from the cache: lists entries, finds a trial's, and trims old or over-budget entries only inside `sources/` with our record (D-160, D-199) | `list_entries()`, `entries_under()`, `remove_entries()`, `remove_all()`, `trim_cache()`, `working_folders()` |
| `core/sidecar_names.py` | How a sidecar beside a source is named: full name, dots → `_`, plus a tag (D-160) | `beside()`, `flat_name()` |
| `core/artifacts.py` | Registry of authored file and export kinds (D-197); cache excluded | `SESSION_SCHEMA_VERSION`, `KINDS`, `ArtifactKind`, `get_kind()` |
| `core/artifact_io.py` | Validate, stage, sync and atomically publish files or directories; waits out a momentary Windows refusal (scanner, or a reader racing a replace). Read authored sidecars through `read_text()`, never `Path.read_text`, or a racing read drops the user's work on adopt | `publish()`, `publish_dir()`, `read_text()` |
| `core/artifact_provenance.py` | Versioned provenance and JSON companions for strict external layouts | `record()`, `write_companion()` |
| `core/annotation_io.py` | Headless CSV writer for timeline point and range markers | `write_marker_rows()`, `MARKER_COLUMNS` |
| `ui/coverage_lanes.py` | Where each source has data, where its alignment is **measured** rather than extended past the last sync point, and where it stops and resumes. Always the whole session — never auto-ranged to the overlap | `CoverageLanes`, `SourceCoverage`, `SourceCoverage.extrapolated()` |
| `ui/sync_acceptance.py` | Gathers what the wizard may offer -- references on their own clocks with their accepted mappings, targets acceptance can place -- and places a video, sensor, or trigger file by one path for accept, undo, and redo (D-201) | `collect_sync_evidence()`, `install_sync_mapping()`, `accept_sync_proposal()` |
| `ui/trigger_dialog.py` | Where the user says what each trigger column **is**. Leads with the kind, because the difference between a strobe and a trigger is the difference between an exact mapping and a fitted one | `TriggerEvidenceDialog`, `TrainChoice` |
| `engine/trigger_worker.py` | Reads every declared train in one job, off the UI thread. All or nothing — a partial set leaves the user to notice which train went missing | `TriggerReadWorker`, `TriggerTrainResult` |
| `loaders/trigger_csv.py` | Trigger evidence from a delimited file, either a sampled line or a column of event times. The config declares each train's `TriggerKind` — `suggest_trains` never guesses `frame_strobe` | `TriggerCSVSource`, `LEVEL`, `TIMESTAMPS` |
| `core/session.py`, `core/session_io.py` | `.avv` session JSON and content-addressed exact-sync sidecar I/O (`exact-sync-<digest>.npz` reused when unchanged, stale sidecars pruned on publish), schema v15: `plot_view_mode`, `pinned_channels`, `reprojection_markers`, `prop_tracking`, and `stimulus_blinkers` (D-252, D-255, D-256, D-257); v14 adds per-channel visibility overrides (D-202); v13 adds imaging stacks with their import choices, time map and display view (D-190); v12 holds drift as ms/h (D-184); earlier versions retain their defaults | `SessionState`, `VideoEntry`, `ImagingEntry`, `SensorEntry`, `MarkerEntry`, `SyncProvenance`, `exact_mapping_dir()`, `exact_pair_filename()` |
| `loaders/imaging_loader.py` | Lazy HDF5 hyperslab and TIFF page readers (plain, OME, ScanImage-interleaved); per-channel reads; a missing dataset/axes/depth/frame rate raises `ImagingChoiceRequired` rather than being guessed | `HDF5ImagingLoader`, `TIFFImagingLoader` |
| `core/imaging_axes.py` | Default reading of a stack's dimensions (valid tag, else sizes) and every valid alternative, named by meaning and size for the pane's Axes list | `default_axes()`, `axis_choices()`, `describe_axes()` |
| `core/imaging_display.py` | Headless display maths: per-channel reference window + brightness/contrast, centred odd-length moving average, planar `[0..255]` `np.fmax`/`np.fmin` additive colour overlay (D-270) | `ImagingView`, `ChannelView`, `compose()`, `average_range()`, `auto_window()` |
| `engine/imaging_probe.py` | Registered background metadata probe; emits `finished`, `needs_choice` or `error` | `ImagingProbeWorker` |
| `engine/imaging_reader.py` | The pane's reader thread: coalesced requests, byte-bounded raw-plane cache, render off the UI thread | `ImagingReadWorker` |
| `ui/imaging_pane.py` | Imaging viewer below the 3D view, following the master clock; owns the reader thread; picture and display controls only — offset, drift, properties and removal are the card's (D-196) | `ImagingPane` |
| `ui/imaging_card.py` | An imaging stack's Sources card: picture summary, Timing disclosure, overflow (Properties, Copy details, Remove) | `ImagingInfoWidget`, `describe_picture()` |
| `ui/imaging_controls.py` | Headed Channel / Colour / Brightness / Contrast grid: a named tick box per acquired channel (always shown), its display colour apart; Average (Off, ±1 … ±15 frames), temporal projection (`Mean`/`Max`/`Std`), `Clip`, `All ROIs`, optional `ROI names` (off by default), `Auto`, and `Full range` levels below (D-267, D-270) | `ImagingControls` |
| `loaders/nwb_roi_grid.py` | Every ROI of an NWB plane segmentation as one tile of a grid image per frame: raw crops when an image series on that plane covers the masks, else the ROI's ΔF/F (or fluorescence) on its mask; offered by the NWB session beside the series | `NWBRoiGridSource`, `find_roi_grids` |
| `loaders/roi_grid_layout.py` | Shared ROI mask crop geometry and guttered tile packing for NWB and AOL cell grids | `geometry()`, `pack()`, `mask_crop()` |
| `loaders/aol_microscope_trial.py` | Read-only MATLAB v7.3 microscope trial metadata (timing fields read directly or through MATLAB cells), line timing, display-oriented tile layout, the lab's green-channel record; `verify=False` reads names only for scans | `MicroscopeTrial`, `read_trial()`, `is_microscope_trial()`, `tile_origins()`, `declared_green_channel()` |
| `loaders/aol_ribbon_scan.py` | "Imaging Stack (MATLAB)": a trial as one gutterless mosaic, `trial_folders` for an experiment, each trial at its stored `trial_starts` (three trials cached), or one `RibbonScan_ROI_*.mat` raw (`uint16`, its own line-clock times, `Log.txt` rate before asking); planes as MATLAB shows them (D-203, D-204) | `AOLRibbonScanSource` |
| `loaders/aol_mosaic_layout.py` | Where each ribbon tile sits: the controller-style branch tree from `thin_mask.mat` (branches as columns, segments stacked, population patches packed), the lab's analysis map, or a square grid (D-204) | `choose_layout()`, `branch_layout()`, `analysis_layout()`, `MosaicLayout` |
| `loaders/aol_camera_join.py` | "Video (Joined Trials)": a camera's per-trial recordings read in place from a manifest (each file at its trial's start and real recorded end, gaps kept) with monotonic per-trial counter rebasing across `*-relative times.txt` and `.csv`/`.txt` camera timing files, preserving `segments` on `.avv` save; where camera recordings are looked for (trial folders, beside them, the camera data folder, a sibling `<date>/<experiment>` mirror) (D-205, D-208, D-258) | `AOLJoinedCameraSource`, `find_recordings()`, `recording()`, `camera_segments()`, `joined_timing_summary()`, `configure_camera_roots()` |
| `ui/video_levels.py` | Each camera's display levels: the one authority the pane popover, the inspector panel, undo (`SetVideoLevelsCommand`) and the session go through; applies to the decoder and the pane's pressed levels button (D-209) | `request()`, `request_auto()`, `measured()`, `apply()`, `restore()`, `saved()` |
| `ui/tracking_timing.py` | A pose source's timing and reader teardown after load: overlay calibration to its camera's frames, live Offset/Drift for its overlay and 3D readers, the source card's lock while a camera times it, and releasing readers/pins before removal or provisional-rate rebinding (D-214) | `calibrate_overlay_timing()`, `apply_mapping()`, `timing_owner()`, `show_timing_owner()`, `release_pose_source()`, `teardown_for_rebind()` |
| `engine/stimulus_grid_export.py` | Stimulus grid movie: picture rows (cameras, imaging) by event columns, sensor bands beneath; output schedule merges every row's frame changes (D-210) | `export_stimulus_grid()`, `GridVideo`, `GridImaging`, `GridBand`, `plan_grid()` |
| `engine/stimulus_grid_bands.py` | One band per sensor group: streams in colour, events faint, mean bold, overlay ≤4 else stacked lanes on one amplitude, trigger line and cursor (D-210) | `GridBand`, `GridStream`, `event_mean()`, `stack_height()` |
| `engine/stimulus_grid_imaging.py` | An imaging row rendered by the viewer's reader with its view and zoom crop, frames held by `frame_index_at` (D-210) | `GridImaging`, `ImagingRow` |
| `ui/stimulus_grid_rows.py`, `ui/stimulus_grid_sources.py`, `ui/annotation_grid_export.py` | The dialog's Rows list (tick, reorder, per-group overlay/stacked, size estimate), session snapshots (queued plot rows, TTL/trial/Log/per-label Annotation event sources, camera blinker specs, per-event clips), and `Export Annotation Grid…` / `AnnotatedFramesExportWorker` aligned `.png` frame exports (D-210, D-257) | `GridRowsPanel`, `camera_rows()`, `imaging_rows()`, `sensor_groups()`, `event_sources()`, `event_clips()`, `has_stimulus_inputs()`, `has_annotation_grid_inputs()`, `export_annotation_grid()`, `AnnotatedFramesExportWorker` |
| `engine/blinker_render.py`, `ui/stimulus_blinker.py` | Registered `camera.stimulus_blinker` TTL indicator circle: worker-safe `GridBlinker`, shared `draw_blinker_circles()`, revision-cached threshold/active-low settings, undoable `StimulusBlinkerStore`, and plot/View menu channel pickers coloured by `trace_color` across live video, snapshots, and grid exports (D-257) | `GridBlinker`, `StimulusBlinkerStore`, `StimulusBlinkerStore.forget_source()`, `active_blinkers_at()`, `draw_blinker_circles()`, `toggle_channel_blinker()`, `populate_blinker_menu()` |
| `loaders/aol_camera_recordings.py` | Camera recordings dropped without trials: finds their microscope experiment (sibling `<date>/<experiment>` or the saved-data setting), or joins each camera's recordings on the camera clock (D-208, D-217) | `trials_for()`, `by_clock()`, `is_plain()` |
| `loaders/aol_trial_encoder.py` | "Rotary Encoder (MATLAB)": the wheel speed (rpm) the controller logs in each trial's `params.mat`, each trial at its stored start and bounded by its stored length (D-217); only `encoder_velocity`, and not added when an open camera session has `encoder_log.txt` (D-208) | `AOLTrialEncoderSource`, `read_wheel_speed()`, `has_wheel_speed()` |
| `loaders/aol_trial_stimulus.py` | The stimulus TTL a trial commanded, rebuilt from the controller object's saved settings (`#refs#` group with Delay/PulseWidth/N_Stims/Period/EnableInFuncProtocol); exact edges, 1 kHz between, flat when off. `AOLTrialEncoderSource` serves it as `stimulus_ttl` beside `encoder_velocity` (D-211) | `read_stimulus()`, `StimulusSchedule`, `ttl_trace()` |
| `loaders/aol_trial_matching.py` | Camera recordings paired with microscope trials by clock: zone from trial folder names, camera-PC skew by consensus, one-to-one in time order, then a lone leftover by order; off-trigger recordings keep their clock offset (D-208). Also the single-camera trial search (D-202) | `match_cameras()`, `CameraRecording`, `CameraPairing`, `first_frame_stamp()`, `match_trial()` |
| `loaders/aol_microscope_session.py` | One-trial or experiment-folder microscope session scan; drops derived outputs outside `roi_activity` | `AOLMicroscopeTrialSource`, `is_microscope_trial()` |
| `ui/imaging_frame_view.py` | The imaging picture with its own zoom strip (including checkable `Pan imaging view` toggle beside `Reset zoom`, left-drag panning when zoomed in, and `Escape` exit) and pan, cached `All ROIs` polygon layer, or a message in its place; replaces the QLabel that could not shrink below its last pixmap (D-270) | `ImagingFrameView`, `set_pan_mode()` |
| `ui/zoom_controls.py` | Zoom in / zoom out / reset glyph strip shared by the video, imaging and 3D panes; each owner keeps its own zoom | `ZoomControls`, `ZOOM_STEP` |
| `ui/imaging_integration.py` | Import, choice prompts, mapping, coverage, undo and session placement for imaging sources | `load_imaging()`, `restore_entries()`, `record_view()` |
| `core/inspection.py` | Headless dataclasses for import stats + integrity (D-020); carries recorded messages into the sidecar manifest (D-078) | `ImportReport`, `IntegrityFlags`, `SourceInspection` |
| `core/interval_series.py`, `core/imaging_rois.py` | Headless rate-capped uniform interval/step-series grid sampler + timestamp sanitizer (`strictly_increasing_indices()`, `sample_interval_grid()`, preventing false `build_gap_mask` plateaus on NWB `TimeIntervals`, bouts, and stimuli) and format-neutral 2D segmentation mask/crop geometry, outer boundary polygon contour tracer, and vectorized `F(t)` LUT painter (`trace_mask_contour()`, `extract_label_mask_rois()`, `extract_cropped_mask_rois()`, `paint_roi_values_on_lut()`) (D-270) | `strictly_increasing_indices()`, `sample_interval_grid()`, `trace_mask_contour()`, `extract_label_mask_rois()`, `extract_cropped_mask_rois()`, `paint_roi_values_on_lut()` |
| `core/messages.py` | Headless record for free text the rig stored with the data (D-078) | `Message`, `clean()`, `bounded()`, `MAX_MESSAGES` |
| `core/triggers.py` | What a TTL train is evidence **of**, which depends on which way the wire ran. Keeps both edges, so a strobe is timestamped at its exposure midpoint and carries its duration | `TriggerKind`, `TriggerTrain`, `extract_pulses()`, `locate_drops()`, `reconcile_with_frames()` |
| `core/alignment.py` | The model ladder: exact → piecewise → affine → shift → unvalidated, chosen from the evidence and the span rather than offered as a dropdown | `choose_method()`, `fit_piecewise()`, `drift_is_identifiable()`, `residual_trend()`, `demote_to_shift()` |
| `core/sync.py` | Headless synchronization evidence/model layer (D-026, D-201). Carries match rate, ambiguity margin, plausible-rate search, physical exact-evidence contract, precision quality, and bounded display summary | `SyncEvent`, `SyncProposal`, `AlignmentMethod`, `SyncFit.describe()`, `prepare_display_summary()`, `SyncProposal.applicable`/`.refusal` |
| `core/channel_reader.py` | Master-clock view of a cached channel + scoped identity (D-045). `sample_at()` retains cursor clamping; `available_sample_at()` rejects times outside coverage or inside timestamp gaps for prop motion evidence | `MappedChannelReader`, `ChannelKey`, `disambiguate()` |
| `core/point_edits.py` | Hand corrections to tracked points, in memory — sparse overrides keyed by `(source, body part, sample index)`. HEADLESS. **Never writes the pose file or its cache** (D-099) | `PointEditStore`, `PointKey`, `PointMove` |
| `core/point_edit_sidecar.py` | Where those corrections live: `<pose name>_<ext>_avialfix.csv` beside the source, written on every edit. Commented header, atomic replace, emptied never deleted (D-099) | `sidecar_path()`, `is_correction_path()`, `read()`, `write()` |
| `core/calibration.py` | Multi-camera calibration in anipose's `calibration.toml` form (OpenCV model, no OpenCV). Linear triangulation, normalized pinhole projection (`project_normalised()`), radial/tangential fold-over validity masking (`valid_distortion_mask()`), and fitting a camera from 3D↔2D pairs when the file is lost — a fitted camera **projects** correctly but its intrinsics are not physical (D-112, D-262) | `CameraModel`, `CameraModel.project_normalised()`, `CameraModel.valid_distortion_mask()`, `Calibration`, `read_calibration()`, `write_calibration()`, `triangulate()`, `fit_camera()` |
| `core/calibration_ref.py` | Which calibration a session uses: `pose-3d/calibration_ref.txt` (video names + one `.toml` path), copied between experiments from the same rig; falls back to `calibration.toml` in `pose-3d/` or the session folder. A Windows path (`C:/…`, `\\server\…`) is kept as written, never joined onto this folder. **Never overwritten**: `keep_aside()` renames an existing one to a dated name first (D-112, D-114) | `locate()`, `read_ref()`, `write_ref()`, `keep_aside()`, `unused_name()`, `camera_names()`, `pose3d_dir_for()` |
| `core/custom_markers.py` | Hand-placed 3D markers: store keyed `(name, frame)`, plus their files — `<Cam>_eks_custom_markers.csv` (DLC layout, the clicks, **the authority**) beside each 2D pose file and `_eks_custom_markers.csv` (anipose layout, derived) beside the 3D one. HEADLESS (D-112) | `CustomMarker`, `CustomMarkerStore`, `write_2d()`, `read_2d()`, `write_3d()`, `read_3d()`, `is_custom_marker_path()` |
| `ui/controllers/custom_marker_controller.py` | Add 3D Marker end to end: name → calibration (`calibration_controller`) → one click per camera → triangulate → `SetCustomMarkerCommand`. Also drag re-triangulation, delete, persistence and adoption. A camera with no 2D pose file keeps its markers in `pose-3d/`, never beside the video (D-112, D-114) | `toggled()`, `on_clicked()`, `on_moved()`, `delete()`, `persist()`, `adopt()`, `points_at()` |
| `core/wheel.py`, `core/rotary_motion.py`, `core/rotary_calibration.py` | A running wheel as a model: what was declared (`WheelSpec`: bar count, units, radius), clicked (`EndClick`), fitted (`WheelGeometry`, `WheelFit`), and what turns it (`EncoderBinding`, `WheelCheck`). `PeriodicRotaryMotion` corrects an unwrapped degree encoder reading with positive gain and repeatable periodic harmonics; `EncoderBinding` applies its independently video-verified direction to the whole transfer. `fit_periodic_rotary()` turns generic cyclic observations into an explicitly unaccepted `RotaryCalibrationProposal`, with residuals; it knows no rig, camera or file schema. `bar_ends(turn)` generates every bar; `project_bars()` into a camera; `Wheel.bar_diameter` is the display-only value set by eye, in the measured radius's units, converted to calibration units by `Wheel.world_per_unit` (fitted ÷ measured radius), drawn as cylinders in the 3D view only (D-128, D-129, D-130, D-221, D-222). `fit_issue()` is the one quality rule; it words a "Poor fit" warning and never hides a wheel (D-121, D-123). HEADLESS (D-113) | `Wheel`, `EncoderBinding.turn()`, `PeriodicRotaryMotion`, `RotaryHarmonic`, `RotaryObservation`, `RotaryCalibrationProposal`, `fit_periodic_rotary()`, `WheelGeometry.bar_ends()`, `project_bars()`, `fit_issue()`, `facing()`, `camera_centre()` |
| `core/belt_rollers.py`, `core/physical_props.py`, `core/ladder_support.py`, `core/plane_view.py`, `core/visual_prop_tracking.py`, `core/prop_motion_calibration.py` | Headless prop foundation (D-149, D-154, D-157, D-162–D-165, D-227, D-262): ladder clicks resolve independently (rejecting extreme stereo mismatches); a ladder declares side-rail or centre-beam support (`support_bars()`) and an optional `RungPattern` extrapolated per view (`lay_out_rungs()`, lens-aware homography in `PlaneView(..., camera=...)` and 2×2 Gram oblique 3D spacing); a step may carry an irregularity tag; a belt is placed from four non-collinear clicked top corners (`rollers_from_corners()`) or one camera's `BeltSideView.plane_view(camera_model)`, sized by measurements; measured two-roller belts have analytic loop motion and tessellated surfaces, while legacy point paths remain; ball quaternion channels (including `BallBinding.invert_quaternion` / `visual_rotation()`) and visual frames retain evidence. Saved channel checks fit non-mutating belt phase/physical-scale and conditioned 3-axis ball sensor-axis proposals with pixel residuals. `belt_visual_problem()` and `ball_visual_problem()` distinguish geometry mismatch and ambiguous evidence (including roller midplane `AMBIGUOUS_CROSSING`). Fixed support never follows material motion. `PropStore` holds all four kinds (case-insensitively deduplicated on `load()`); `WheelView` filters it. Observers never write files | `BeltRollers`, `BeltSideView`, `rollers_from_corners()`, `side_rollers()`, `PlaneView`, `BeltProp`, `support_bars()`, `lay_out_rungs()`, `RungPattern`, `LadderLayout`, `StepIrregularity`, `BallProp`, `BallBinding.visual_rotation()`, `BeltMotionCalibrationProposal`, `BallMotionCalibrationProposal`, `fit_belt_motion()`, `fit_ball_motion()`, `BeltVisualFrame`, `BallVisualFrame`, `belt_visual_state()`, `belt_visual_problem()`, `belt_visual_travel()`, `ball_visual_state()`, `ball_visual_problem()`, `PropStore`, `WheelView` |
| `core/prop_context.py`, `core/prop_write_queue.py`, `ui/prop_context.py` | Immutable portable projection snapshots and explicit source references; one worker-drained latest-revision queue; saved reference-camera and projection resolution without calibration-file IO (D-245) | `PropCamera`, `PropContext`, `PROP_VERSION`, `PropWriteQueue`, `capture()`, `models()`, `frame_and_time()`, `frame_master_time()` |
| `core/prop_file.py`, `core/wheel_file.py` | Canonical versioned `pose-3d/<name>_prop.toml` records (`PROP_VERSION = 3`) for all four kinds, preserving wheel fit/click/binding evidence (`write_removed()` keeps `removed = true` tombstones enforced across ancestor `pose-3d/` discovery in `PropFileReadWorker`), optional versioned periodic encoder transfer, `BallBinding.invert_quaternion`, and kind-specific geometry. No legacy wheel-sidecar reader; damaged/future records report per-file issues without hiding good props (D-262) | `write_prop()`, `write_ladder()`, `write_belt()`, `write_ball()`, `write_wheel()`, `write_removed()`, `read_prop_records()`, `read_props()`, `read_wheels()`, `prop_path()`, `PropFileIssue` |
| `core/prop_feature_catalog.py`, `core/prop_tracking_selection.py`, `core/prop_tracking_eval.py`, `core/prop_tracking_kinematics.py`, `core/prop_tracking_export.py` | Headless physical-prop trajectory evaluation, 3D/2D feature catalog (`prop_has_3d_geometry()`, `ladder_2d_feature_pixels()`, `disambiguated_derived_prefix()`), landmark/target/derived-channel selection (`PropTrackingSelectionStore`, undoable via `SetWheelCommand` / `SetPhysicalPropCommand` / `RemoveSourceCommand` selection snapshots), physical-unit wheel `rim_speed`, sparse visual keyframe linear/SLERP interpolation, 2nd-order Lagrange VFR gradients, ball back-hemisphere occlusion & distortion fold-over masking, and `<Prop>_prop_3d.csv` / `<Camera>_<Prop>_prop_2d.csv` export writers with `"linear_unit"` & `"artifact_kind"` provenance (`is_prop_tracking_3d_csv()`) (D-256, D-262) | `PropTrackingSelectionStore`, `prop_features_for()`, `prop_has_3d_geometry()`, `ladder_2d_feature_pixels()`, `disambiguated_derived_prefix()`, `derived_specs_for_prop()`, `evaluate_prop_3d()`, `project_prop_to_camera()`, `is_prop_tracking_3d_csv()`, `write_prop_3d_csv()`, `write_prop_2d_csv()` |
| `engine/prop_tracking_job.py`, `engine/prop_tracking_sampling.py`, `ui/prop_tracking_dialog.py`, `ui/prop_tracking_export.py`, `ui/prop_tracking_channels.py` | Off-thread prop CSV export job (`PropTrackingJob`), cross-channel timestamp-verified quaternion SLERP & `FrameGaps`-aware reference-frame resolution, `Edit → Pick Prop Tracking Features…` dialog, `Export Changes` offer/validation glue, and `DerivedPropChannelsWorker` live kinematic plotting inside `sources/` cache with undoable row hiding and coalesced background refreshes on prop/alignment changes (D-256, D-262) | `PropTrackingJob`, `PropTrackingDialog`, `available_prop_tracking_exports()`, `DerivedPropChannelsWorker`, `schedule_derived_prop_refresh()`, `refresh_derived_for_source()` |
| `core/rois.py`, `ui/roi_tool.py`, `ui/roi_dialog.py` | Headless 2D arena ROIs (`RectROI`, `CircleROI`, `PolygonROI`, `WellGridROI` `PlaneView` multi-well grids) & cross-hatched exclusion masks, vectorized pure-NumPy rasterization, `<video>_avialroi.toml` sidecars (`SetCameraROIsCommand`, `SetROICalibrationCommand`, `SessionState.rois` & `roi_calibrations`), and non-modal `Edit → Arena ROIs & Masks…` click placement under `tracking.rois` (D-263, D-266) | `ROISpec`, `ROIStore`, `rasterize_roi()`, `combined_arena_mask()`, `write_rois()`, `read_rois()`, `read_roi_calibration()`, `ROITool`, `ROIDialog` |
| `core/roi_calibration.py`, `core/physical_animal_form.py`, `core/physical_pose_export.py`, `engine/physical_pose_job.py`, `ui/roi_calibration_dialog.py`, `ui/physical_pose_dialog.py`, `ui/physical_pose_export_ui.py` | Zero-checkerboard click-based ROI physical calibration (`scale_2pt`, `homography_planar` with `part_heights`, `box_3d_pnp` + `build_multi_camera_roi_calibration()`, `arena_frame_3d`), perspective-corrected 2D/3D pose mapping & articulated animal body-form morphometry (`infer_body_form_spec()`, `evaluate_physical_mapped_pose()`), live `DerivedPhysicalPoseWorker` pyramid plots, registered 2D/3D `tracking.physical_form` visualization, and `File → Export Changes…` `*_physical_3d.csv` export (`PhysicalMappedPoseJob`, `EditProgram`-aware, `AOLEksLoader` round-trip) (D-266) | `CalibrationAnchor`, `PhysicalROICalibration`, `fit_scale_2pt()`, `fit_planar_homography()`, `fit_camera_from_roi_3d()`, `fit_arena_3d_alignment()`, `PhysicalBodyFormSpec`, `evaluate_physical_mapped_pose()`, `write_physical_mapped_pose_csv()`, `PhysicalMappedPoseJob`, `DerivedPhysicalPoseWorker`, `ROICalibrationDialog`, `PhysicalPoseDialog` |
| `core/analyzer_api.py`, `core/classical_csv_writer.py`, `engine/analyzer_worker.py`, `ui/analyzer_host.py`, `ui/analyzer_dialog.py`, `ui/plugin_overlay_painter.py` | Headless `VideoAnalyzerPlugin` contract, streaming DLC 2D / 3D / trigger-event CSV writers, off-thread `VideoAnalyzerWorker`, dynamic `OverlayLayerSpec` registration & CVD-safe `PluginFrameOverlay` painter, `Edit → Run Video Tracker / Analyzer…` auto-import into `Fix Tracker`/`Fix Identities…`, and non-modal `PropProposalReviewDialog` (`Rule 8`) (D-263) | `VideoAnalyzerPlugin`, `AnalyzerContext`, `AnalyzerResult`, `PropMotionProposal`, `write_dlc_2d_csv()`, `write_tracked_3d_csv()`, `write_event_timeseries_csv()`, `VideoAnalyzerWorker`, `AnalyzerHost`, `VideoAnalyzerDialog` |
| `core/arena_props.py`, `core/arena_shapes.py`, `core/arena_prop_io.py`, `core/ball_fit.py`, `core/prop_eval_helpers.py`, `core/prop_kinematics_helpers.py`, `core/prop_optical_helpers.py`, `core/optical_prop_kinematics.py`, `core/visual_operant_detectors.py`, `core/prop_animal_interactions.py`, `engine/optical_prop_worker.py`, `ui/arena_prop_controls.py`, `ui/arena_param_fields.py`, `ui/ball_placement_controls.py`, `ui/optical_prop_controls.py`, `ui/optical_prop_preview.py`, `ui/optical_prop_staging.py`, `ui/session_prop_restore.py`, `ui/changes_panel_props.py` | Fifth physical-prop kind `ArenaProp` (`kind = "arena"` in v3 `_prop.toml`, 14 3D or 1-camera `PlaneView` shapes incl. `multi_well` & `operant_lever`, annular `ArenaZone.holes`, `anchor_clicks` re-triangulation via `resolve_with_calibration()`), 3D/1-cam click-fitted `BallSurface` (`fit_ball_3d()`, `ball_from_camera_circle()`), Rule-8 temp-staged optical ball/belt/wheel kinematics (`stage_optical_csv()`, `publish_accepted_optical_csv()`, 1-cam orthographic FicTrac), Schmitt-trigger/beam-occlusion/articulated-template/rhythm operant ROI → synthetic TTL detectors, 2D & shared-frame 3D animal-to-prop distance/bearing/gaze/zone/foot-slip channels (`EditProgram`-aware), `Edits` prop/ROI/calibration rows, and `.avv` session prop/derived/live-form/trigger restoration (D-264, D-269) | `ArenaProp`, `ARENA_SHAPES`, `fit_ball_3d()`, `fit_ball_2d_circle()`, `ball_from_camera_circle()`, `resolve_with_calibration()`, `track_optical_ball()`, `track_optical_belt()`, `track_optical_wheel()`, `detect_roi_led_or_beam()`, `detect_articulated_state()`, `compute_prop_animal_interactions()`, `OpticalPropWorker`, `ArenaPropControls`, `BallPlacementControls`, `OpticalPropControls`, `stage_optical_csv()`, `restore_session_prop_state()` |
| `analyzers/particle_tracker/`, `examples/plugins/avialsync-plugin-particle-tracker/` | Built-in zero-AI `ClassicalParticleTrackerPlugin` (shipped in PyPI wheels and desktop installers via `_BUILTIN_ANALYZERS` and `avialsync.analyzers` entry point; pure NumPy/SciPy, zero OpenCV) plus standalone `src/`-layout third-party analyzer plugin template: percentile/EMA/Beer–Lambert backgrounds, 16-bit texture-variance albino mode, Viterbi head–tail & larval tail arcs, Kalman RTS smoother / 3-mode IMM / SMC particle filter, Hungarian + GMM multi-animal linking, 3D epipolar triangulation, and 4-stage wired-animal de-cabling (D-265) | `ClassicalParticleTrackerPlugin` |
| `ui/props_app.py`, `ui/props_panel.py`, `ui/prop_motion.py`, `ui/wheel_tab.py`, `engine/prop_motion_calibration_worker.py` | One Props inspector switches among ladder clicks, wheel placement/review (`WheelTab` binds `ActionCheckBox`es to `View → Overlays`), and belt/ball geometry, channel binding, visual tracking, checks, and explicit video-fit review/apply. Belt/ball geometry edits retain visual clicks and immediately report whether the declaration matches them (D-162). The registered camera/3D overlay draws fixed support and observed moving marks separately; `prop_motion` reads gap-aware mapped channels at presentation time or solves exact visual frames. The calibration worker produces a proposal off the UI thread; applying it is one document command. Sidecar IO uses registered jobs | `PropsApp`, `PropsPanel`, `PropsTab`, `WheelTab`, `PropMotionCalibrationWorker`, `frame_time()`, `material_point()`, `visual_state()`, `check_click()`, `fit_motion()`, `apply_motion()` |
| `ui/prop_support_drawing.py`, `ui/belt_placement.py`, `ui/belt_placement_controls.py` | Dashed extrapolated rungs and support bars per camera and in 3D; belt placement clicks (solid where clicked, dashed where projected); turning four placement clicks plus typed measurements into belt fields (D-164, D-165) | `rung_pixels()`, `rung_positions()`, `placement_pixels()`, `side_view_pixels()`, `place()`, `kept()`, `BeltPlacementControls` |
| `ui/label_layout.py` | Places every overlay label after the geometry: pill backing, inside the picture, clear of labels, marks and pane chrome, fewest crossed lines, leader line when pushed out (D-166) | `LabelLayout` |
| `ui/prop_overlay.py`, `engine/prop_file_worker.py` | Registered physical-prop drawing distinguishes observed squares from dashed projections and leaves unknown points unjoined. `PropFileReadWorker` and `PropFileWriteWorker` keep all four prop kinds' sidecar IO off the UI thread (D-132, D-155) | `draw_props()`, `PropFileReadWorker`, `PropFileWriteWorker` |
| `ui/prop_record_controls.py` | Shared live Save / Remove actions, button presentation, accessibility, and availability explanations for all four prop kinds; whole-record saving/removal routes through `PropsApp.save_prop()` / `remove_prop()` | `PropRecordActions` |
| `ui/ladder_pattern_controls.py` | Current first/last and neighbouring-rung modes, shared anchor selection/readiness, preserved pending count, and explicitly named pending-step acceptance | `LadderPatternControls`, `seed_steps()`, `seed_positions()` |
| `core/wheel_fit.py` | Fits a wheel to both ends of 2–3 clicked neighbouring bars. **The bar count is an input**, and **the clicked bars are neighbours in click order**: slots are never re-derived from angles, so a wrong radius cannot scatter them (D-123). Two bars fit two mirrored wheels; a mirror starting 50× worse is refined only for Flip. `fit_labelled()` tries all bars with the typed radius, bars 1–2, then the clicks' own radius; a typed radius more than 2× off the clicks gives way even if reprojection looks plausible (D-161). Otherwise it keeps the first plausible fit, or the first that exists | `fit_wheel()`, `fit_labelled()`, `LabelledFit` |
| `core/wheel_check.py` | Tests the encoder against the video: a click on any bar end fixes the turn modulo one bar gap; two informative checks settle the direction. The same durable checks become generic cyclic observations for rotary fitting (D-113, D-222) | `observed_turn()`, `motion_observations()`, `check()`, `settle_sign()`, `CheckResult` |
| `core/toml_format.py` | The TOML writer shared by `calibration.toml`, wheel, and prop files, laid out as anipose writes; quoted strings also escape pasted control characters so a prop label can reopen | `toml_value()`, `write_atomic()` |
| `ui/controllers/rig_paths.py` | Where a recording's pieces are, for the marker, calibration and wheel controllers alike: camera names, open videos, the shared recording's `pose-3d` folder (also for generic cameras in subfolders), each camera's 2D pose file, and **the one frame-on-screen authority** (D-114, D-132). Helpers take `RigPathsContext`, not a window (D-148) | `RigPathsContext`, `camera_name()`, `open_videos()`, `pose3d_dir()`, `pose_2d_file()`, `frame_at()` |
| `ui/controllers/calibration_controller.py` | The rig's calibration: resolve, import, fit (background job), and reprojection. The Import/Compute question is asked **only** for a gesture that asked for it; an overlay switch or Show All posts a notification with "Choose Calibration…" instead (rule 11). `CalibrationError` goes through `report_failure` (rule 12) (D-114). `calibration_quietly` is retried as each camera pane is added and extends a calibration taken with fewer cameras open, so wheels and markers read back from disk draw on every camera of a reopened session (D-125) | `CalibrationState`, `acquire_calibration()`, `resolve_calibration()`, `calibration_quietly()`, `reprojected()`, `reprojection_toggled()`, `REPROJECTION_OVERLAY` |
| `ui/marker_overlay.py` | What a camera's overlay draws besides the tracking: hand-placed markers (rings, grabbable in Fix Tracker), reprojection (crosses), the wheel (lines). `ResolvedPoint` lives here (D-114) | `MarkerOverlayMixin`, `ResolvedPoint` |
| `ui/video_grid_overlays.py` | Routes tracking, corrections, markers, reprojection and the wheel to panes, holding each for a pane built later (D-114) | `GridOverlayMixin` |
| `ui/controllers/wheel_controller.py`, `ui/controllers/wheel_rotation.py`, `engine/rotary_calibration_worker.py` | Wheel placement starts from Props: select any point 1A–3B or Next Point. Each click re-projects at once and **generates the wheel as a registered background job** (`WheelFitWorker`, one at a time, a click during it fitted when it returns); the Wheel page says "Generating wheel…" and Done Labelling waits for the latest clicks' fit (rule 3, D-123). Done Labelling is live from the moment both ends of bars 1 and 2 have two real camera clicks each and stays live through bar 3 (D-122). **The wheel is always drawn, however poor**; a poor fit is a warning with Re-place, never hidden (D-123). `wheel_rotation` collects later-frame clicks, fits a generic periodic proposal in `RotaryCalibrationWorker`, and explicitly applies it as one undoable binding command (D-222). A plugin-supplied generic model follows the same review path. The notification strip says when it is first generated. Done Labelling is one `SetWheelCommand`. Action availability refreshes when a queued video pane is created | `toggled()`, `on_clicked()`, `select_end()`, `next_end()`, `accept()`, `start_checking()`, `start_motion_calibration()`, `wheel_rotation.start()`, `wheel_rotation.fit()`, `wheel_rotation.apply()`, `stop_checking()`, `replace()`, `reset()` |
| `ui/controllers/wheel_display.py` | What a wheel draws per frame: bars cached by frame index, encoder at the frame's presentation time, read through the plot row's own `MappedChannelReader.available_sample_at` -- the value the Values tab shows -- never a second reader (D-131, D-199); no file IO and no projection on the paint path (D-113, D-116). A projected mark's click target is eight *displayed* pixels at the pane's zoom (D-120) | `pane_drawing()`, `scene()`, `refresh()`, `sample()`, `encoder_binding()`, `frame_and_time()`, `projected_hit_radius()` |
| `ui/controllers/wheel_placement.py` | The wheel being labelled, read without a window: its real clicks, the missing-view projections two clicks give (display only, never fit or file evidence, D-116), when Done Labelling is live (bars 1 and 2, not while a fit is running, D-122, D-123), and the Wheel page's review text, including what `fit_labelled` had to give way (a third bar, or a typed radius — with a units hint when it is ~10×/100×/1000× off) | `WheelPlacement`, `estimate_missing()`, `placement_view()`, `describe_adjustment()`, `end_label()` |
| `ui/controllers/wheel_generation.py` | Generating the wheel being labelled as a registered background job, one at a time, re-running for clicks made meanwhile; announces the first generated wheel and a poor fit once each (D-123) | `refit()` |
| `ui/controllers/wheel_edits.py` | Changing a placed wheel from the Wheel page in Props: bar count, units, radius (re-fit from its own clicks in the background; the latest edit wins), encoder direction and ratio, bar diameter (`preview_bar_diameter` draws a drag without recording; `edit_bar_diameter` commits, and `SetWheelCommand.merge_with` joins a run of diameter-only steps), removal. Each is one `SetWheelCommand` (D-113, D-128) | `edit_spec()`, `edit_bar_diameter()`, `preview_bar_diameter()`, `edit_binding()`, `remove()`, `spec_from()` |
| `ui/wheel_overlay.py` | Painting a wheel over video: thin neutral lines, dashed until accepted, bar 0 ticked; clicked ends are labelled rings and missing-view estimates labelled dashed diamonds. Placement cues elide to the pane width (D-113, D-116, D-120) | `WheelBar`, `WheelDrawing`, `draw_wheel()`, `draw_wheel_clicks()` |
| `ui/wheel_panel.py` | The Wheel page's editor and non-modal review: selected point 1A–3B, click count, Next Point, estimate explanation, fit and Done Labelling. A poor fit leads with "Poor fit" and what to check, then the full report, including the radius the clicks imply (D-123). A placed row can Adjust Rotation (slide the drawn bars onto the video, Save Frame), Fit Rotation, inspect its RMS, and explicitly Apply Proposed Fit (D-222, D-223). Each row also has **Encoder offset**: the encoder source's own offset from its Sources row, applied through `wheel_edits.edit_encoder_offset` (D-124), and **Bar diameter** (`ui/bar_diameter_field.py`: drag previews, release or typing commits, D-128) | `WheelPanel`, `PlacementView`, `describe_fit()` |
| `ui/bar_diameter_field.py` | Slider + number for one wheel's bar diameter, 0 to the gap between bar centres. `previewed` while dragged, `committed` on release or a typed value; never resets a held slider (D-128) | `BarDiameterField`, `show_value()` |
| `ui/cylinder_paint.py` | The 3D view's bars as solid cylinders once a diameter is set: an orthographic band one diameter wide, shaded round, closed by foreshortened end faces, painted back to front (D-129) | `draw_cylinders()` |
| `ui/view_toolbar.py` | The row under the video panes, beside (not under) the 3D view: leftmost Grid View, Flag Frame, Pan Videos, Fix Tracker, Add 3D Marker, Tracking points (`tracking.points`), Show Original Tracking, then Snapshot, Fit All Videos and Fullscreen as glyph `ActionButton`s on their menu actions (D-126, D-174, D-258, D-270) | `ViewToolbar`, `install_grid_view_action()`, `install_pan_action()`, `install_fix_tracker_action()`, `install_tracking_points_action()`, `install_add_marker_action()`, `install_fit_videos_action()`, `install_snapshot_action()`, `install_fullscreen_action()` |
| `loaders/camera_timing.py`, `ui/camera_timing_dialog.py`, `ui/camera_timing_apply.py` | Per-camera text/CSV frame-timing parser, sidecar auto-discovery (excluding pose CSVs), shared sibling AOL trigger epoch (`shared_aol_folder_epoch()`, `CameraFrameTiming.folder_epoch_probed`), frame-number alignment, virtual joined-stream display naming (`core/source.py::source_display_name()`), and `Align → Align Camera Frame Timings…` off-thread probe + undoable exact-mapping / container-PTS switcher (D-258) | `CameraFrameTiming`, `read_camera_frame_timing()`, `discover_camera_timing_file()`, `shared_aol_folder_epoch()`, `align_frames_to_source()`, `relinked_video_config()`, `CameraTimingDialog`, `apply_camera_frame_timing()`, `open_camera_timing_dialog()` |
| `ui/wheel_dialogs.py` | The wheel setup dialog opened from Props; current recording's `SessionLayout.rotary` takes precedence over reusable bar count, units and radius from declared QSettings. The user chooses once in the dialog whether to remember or update defaults, and can forget them without deleting saved prop records | `ask_wheel_setup()`, `WheelSetup` |
| `engine/calibration_worker.py` | Fits the missing `calibration.toml` off the UI thread from the 3D pose + each camera's 2D pose, joined on frame and body part; writes it (`calibration_fitted[-N].toml` when a file is already there) and `calibration_ref.txt`, keeping any previous ref aside (D-112, D-114) | `CalibrationFitWorker`, `CameraFitInput` |
| `engine/wheel_fit_worker.py` | Runs `core.wheel_fit.fit_labelled` off the UI thread for placing and re-fitting a wheel; frozen inputs only; every failure ends the job with `error` so nothing waits forever (D-123) | `WheelFitWorker` |
| `ui/controllers/corrections_controller.py` | Sidecar first, session as the fallback; adopts a pose file's corrections on import and reports a count that does not match. **Also the sample-index ↔ video-frame conversion** (D-099) | `persist()`, `adopt()`, `frame_for()`, `index_for()`, `corrections_by_frame()`, `labeled_frames()` |
| `core/rig_naming.py` | Which camera a file is named after, for the session loader and the import dialog alike; prefix, longest label first (D-146) | `match_label()` |
| `core/pose.py` | What a tracked point is, stated once: loaders declare a `PoseSchema`, consumers read it, nobody splits `_x` off a channel name (D-140) | `PosePoint`, `PoseSchema`, `canonical_name()`, `split_channel()` |
| `core/pose_header.py` | The DLC/LightningPose CSV header detail: 3 rows, or 4 when multi-animal; builds the schema via `PoseHeader.pose_schema()` (D-136, D-140) | `read_pose_header()`, `parse_pose_header()`, `PoseHeader` |
| `core/pose_export.py` | One streamed edited pose copy: raw-column corrections before identity routing, all per-point fields moved, scorer renamed, corrected likelihood forced to 1.0 (D-100, D-145) | `write_corrected_copy()`, `corrected_copy_path()`, `SCORER_SUFFIX` |
| `core/reprojection_selection.py`, `core/reprojected_pose_export.py` | Headless per-camera reprojection marker subset authority (`ReprojectionSelectionStore`) and calibrated 3D-to-2D `*_reprojected.csv` writer preserving DLC/Lightning Pose headers, `scorer`, `likelihood`, and unselected columns (D-255) | `ReprojectionSelectionStore`, `match_3d_to_2d_names()`, `project_frames_to_camera()`, `write_reprojected_copy()`, `write_reprojected_csv()` |
| `engine/reprojected_pose_job.py`, `ui/reprojected_pose_export.py`, `ui/reprojection_markers_dialog.py` | Off-thread `ReprojectedPoseJob`, `Export Changes` eligibility/row wiring, and `Edit → Pick Reprojection Markers…` dialog shared across live camera overlays and exports (D-255) | `ReprojectedPoseJob`, `ReprojectionMarkersDialog`, `available_reprojection_exports()` |
| `core/identity_swaps.py`, `core/identity_groups.py`, `core/identity_sidecar.py` | Accepted lane/part flips, group declarations, and the sidecar beside a pose recording (D-141) | `SwapStore`, `SwapEvent`, `SwapGroup`, `groups_for_schema()` |
| `core/edit_program.py`, `core/edit_cache.py` | One composition of corrections and routes, materialised for affected channels in a fingerprinted edited cache generation (D-142, D-143) | `EditProgram`, `materialise()`, `EditedCache` |
| `core/identity_detect.py`, `ui/identity_panel.py` | Evidence-based candidate detection and the one-group/one-part braid with drag-to-swap, `Source` selector, `Alt+Up`/`Alt+Down` crossing navigation, and **Apply swap** (`Ctrl+Return`); clicking either plot seeks the main timeline (D-144, D-267) | `detect()`, `IdentityPanel`, `event_at()`, `index_at()`, `swap_here_requested` |
| `ui/controllers/identity_controller.py`, `engine/identity_worker.py` | Sidecar adoption, registered edited-cache rebuild, and source-reader repointing; Show original switches readers back without changing edits (D-141, D-142, D-145) | `program_for()`, `refresh()`, `apply_reader_view()`, `MaterialiseWorker` |
| `ui/controllers/identity_view.py`, `ui/identity_braid.py` | One selected group and part's evidence, routing, and command-bus gesture (D-144) | `model_for()`, `detect()`, `swap()`, `BraidModel` |
| `core/dlc_export.py` | Corrected frames as DLC or single-view Lightning Pose labeled data; root-relative images, multi-animal DLC headers, whole pose per frame, blank never `0,0` (D-100, D-198) | `write_labeled_data()`, `LabeledFrame`, `collected_data_path()`, `training_csv_path()` |
| `ui/changes_panel.py` | `Edits` inspector page: one time-ordered list of flags, ranges, corrected points, and accepted flips, plus `1`–`9` behaviour keys, `Export Changes…`, and `Export Annotation Grid…`; selecting seeks and Delete reverses a change through the command bus (D-100, D-145, D-257) | `ChangesPanel`, `ChangeRow` |
| `ui/export_dialog.py` | One row per artifact that has content; retraining adds profile, scorer, and a new bundle-folder destination (D-100, D-198) | `ExportChangesDialog`, `ExportItem` |
| `ui/action_button.py` | A `QPushButton` (`ActionButton`) or `QCheckBox` (`ActionCheckBox`) bound to a `QAction`. Use it wherever a control duplicates a menu command — `QToolButton.setDefaultAction` is Qt's shortcut and does not look like a push button (D-100). `MainWindow._apply_overlay_state` no longer blocks the overlay actions' signals, so followers hear an undo too (D-124) `set_icon_only(glyph)` shows a glyph and keeps the action's text as accessible name and tooltip (D-174) | `ActionButton.set_action()`, `ActionButton.set_icon_only()`, `ActionCheckBox.set_action()` |
| `ui/controllers/changes_export_controller.py` | The one channel the user's own work leaves by; builds the offer and the jobs (D-100) | `available_exports()`, `export_changes()` |
| `engine/changes_export_worker.py` | Writes every selected artifact off the UI thread and reports one answer; publishes complete retraining bundles only after every frame, image, and coordinate validates (D-198) | `ChangesExportWorker`, `AnnotationJob`, `CorrectedPoseJob`, `RetrainingJob` |
| `engine/artifact_write_worker.py`, `ui/controllers/artifact_write_controller.py` | Registered background writer and latest-revision-per-path queue for authored sidecars (D-197) | `ArtifactWriteWorker`, `ArtifactWriteQueue` |
| `ui/export_panel.py`, `ui/export_destinations.py` | Exports inspector buttons follow live File actions; one remembered folder per export kind (D-197) | `ExportPanel`, `choose_file()`, `remember()` |
| `ui/export_sources.py` | Captures all loaded source paths for export guards without growing `MainWindow` or letting controllers inspect its private maps | `loaded_source_paths()` |
| `engine/pyav_reader.py`, `engine/mp4_index.py` | Headless exact-frame reader: pts table (fast `moov` `stream.index_entries` read via `mp4_index_table()` for non-B-frame MP4/MOV files without `ctts`/`cslg`/`moof` or leading `elst` shift, falling back to sorted packet demux), seek, index-keyed LRU (D-075, D-270). No Qt — safe on a worker thread | `PyAVReader.frame_at_time()`, `.frame_at_index()`, `.index_at_time()`, `.time_at_index()`, `.frame_times`, `to_rgb_array()`, `mp4_index_table()`, `mp4_has_reordering_atoms()` |
| `engine/player.py` | Precise 60 Hz tick (`time.perf_counter` delta); MasterClock ↔ panes ↔ UI. Owns the clock, so no drift correction (D-075). **`stop()` is teardown and halts the tick; anything meaning "stop but stay usable" calls `reset()`** (D-104) | `Player.seek()`, `.set_playing()`, `.step_frame()`, `.start()`, `.stop()`, `.reset()` |
| `engine/seeker.py` | Parallel seek across all video panes | `SeekGroup` |
| `engine/drop_worker.py` | Off-thread format-neutral drop classification; delegates folder scanning to `SessionSource` plugins, tags pose `role` (D-046, D-068) | `DropScanWorker` — signals: `finished(candidates, session_layout)`, `error` |
| `engine/partner_search.py` | Registered worker running a session plugin's `find_partner` | `PartnerSearchWorker` |
| `ui/controllers/pairing_controller.py` | Align → Find Matching Recording: search, evidence review, grouped undoable placement of the partner | `find_partner()`, `accept_pair()` |
| `ui/controllers/plugin_controller.py` | File → Plugins (non-blocking startup `seed_plugin_menu()`, `aboutToShow` `fill_plugin_menu()`, folder, reload, switches) and handing plugins their settings (D-270) | `seed_plugin_menu()`, `fill_plugin_menu()`, `publish_plugin_settings()` |
| `loaders/aol_pairing.py` | AOL settings and camera-to-trial search through the plugin hooks | `AOL_SETTINGS`, `find_aol_partner()` |
| `core/plugin_check.py` | Headless plugin check behind `avialsync plugin-check` | `check_path()`, `list_plugins()` |
| `engine/cache_worker.py` | Off-thread cache removal for File → Cache (D-160) | `CacheRemovalWorker` |
| `core/trials.py` | A recording's parts (trials, recordings) placed on one timeline: at their recorded start by default, back to back only when a plugin declares it; overlaps and clockless parts left out and named; the shared gap rule (`GAP_FACTOR`, `FrameGaps`); a stream's holes and spans, the gaps no stream has data in, and the view-only `TimeWarp` that collapses them (D-217, D-218) | `place()`, `Part`, `PartPlan`, `Placement`, `into_slot()`, `FrameGaps`, `holes_between()`, `stream_spans()`, `common_gaps()`, `TimeWarp` |
| `ui/controllers/gap_view.py` | Each source's holes between the session's parts (from its own frames/samples), published to Data Streams; the Collapse Gaps Without Data preference and View action (D-218) | `install()`, `refresh_holes()`, `has_data_between()`, `set_collapse()` |
| `loaders/joined_parts.py` | A stream recorded in parts as one source: `JoinedVideoSource` (part files read in place from a manifest with each file's own keyframe table, any codec) and `JoinedTimeSeriesSource` (each part read by its own loader and config, channels unioned, NaN where a part lacks one) (D-219) | `JoinedVideoSource`, `JoinedTimeSeriesSource`, `loader_name()`, `part_stamp()` |
| `core/columns.py` | Columns computed rather than stored: verified regular times (`RegularTimes`, `fit_regular` — exact match only), scaled/int16 values (`ScaledColumn`), zero-memory gap masks (D-216) | `RegularTimes`, `ScaledColumn`, `fit_regular()`, `no_gaps()` |
| `core/channel_store.py` | A cache entry's per-channel layout: collision-free percent-encoded stems (`safe_channel_stem()`), shared dataset `np.memmap` views, small-array RAM loads, grids, optional gaps, values in place (`_layout.json`), time-only bounds lookup, header-only validation (D-216) | `safe_channel_stem()`, `read_level()`, `read_time_bounds()`, `write_times()`, `columns_intact()`, `ExternalArray`, `InPlaceChannel` |
| `engine/segmented_media.py` | A joined camera's trial files read as one video from a manifest, each file at its `Segment.start` so gaps stay, plus cached per-frame exact timestamp `.npz` writing (`write_exact_mapping()`); `PyAVReader(path)` returns a `SegmentedReader` for `*.segments.json` and `manifest_size_bytes()` sums distinct underlying segment files (D-216, D-217, D-270) | `SegmentedReader`, `manifest_size_bytes()`, `read_manifest()`, `write_manifest()`, `write_exact_mapping()` |
| `engine/in_place_import.py` | Import a binary source without copying its samples: one pass over the file's rows builds every channel's levels (D-216) | `build_in_place()` |
| `loaders/neo_in_place.py` | Open Ephys (neo raw buffers) offered in place; clock checked against every sample number (D-216) | `in_place_channels()` |
| `loaders/nwb_in_place.py` | Contiguous, uncompressed, local NWB series offered in place (D-216) | `in_place_series()` |
| `engine/cache_size_worker.py` | Off-thread measurement of the cache folder for the status-bar readout (D-215) | `CacheSizeWorker` |
| `ui/feedback/cache_indicator.py` | Status-bar `Cache: 1.2 GB` beside a `⋯` holding the File → Cache actions (no one-click delete, D-244); re-measured when every other job has finished, never polled (D-215) | `CacheIndicator`, `format_size()`, `is_measuring()` |
| `engine/export_worker.py` | Off-thread region stats / data slice / clip / snapshot; `ReaderReference.source_id` travels into worker-local readers so export provenance names the actual source and publication cannot replace it | `RegionStatsWorker`, `DataExportWorker`, `SnapshotWorker` (takes a `SnapshotFigure`), `ReaderReference` |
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
| `ui/controllers/{window_shortcuts,window_feedback,workspace_layout}.py` | Keyboard action/focus policy, feedback presentation, and workspace geometry (`splitter/proportions_v3`, `< 0.55` plot-heavy vertical rejection keeping `68:32` visual-media dominance, and `sync_visual_media_layout()` giving `ImagingPane` 100 % top width when 0 videos are loaded) via narrow inputs. No application-window import or private facade; real Qt receivers and live instance hooks stay on MainWindow (D-232, D-268) | `KeyboardContext`, `KeyboardActions`, `WindowFeedback`, `WorkspaceParts`, `WorkspaceLayout`, `WorkspaceLayout.sync_visual_media_layout()` |
| `ui/controllers/{wheel_state,video_load_state,import_state,session_state}.py` | Typed transient state for wheel gestures, bounded video probes, serial imports, and session metadata. JobManager owns worker lifetimes; these objects hold only queue/capacity state (D-148) | `WheelState`, `VideoLoadState`, `ImportState`, `SessionRuntimeState` |
| `ui/video_pane.py` | Decodes and blits one video; ONE path on every OS (D-075). Seeks are id-tagged so `is_seeking` answers only the newest one (D-084): `DecodeWorker.request(request_id, source_time)`, `frame_ready(request_id, index, pts, rgb)`. `video_size` is a property over `VideoSurface`, not a second copy (D-101). **`chrome_rects()` is the contract overlay labels avoid** — never look chrome up by widget name; the OSD is one compact line unless `overlays/osd_detail` is full (D-174) | `VideoPane`, `chrome_rects()`, `set_osd_detail()`, `video_size`, `shows_footage`, `VideoSurface.video_size` |
| `core/video_timing.py` | **The** frame-selection authority — last frame with `pts <= t`. Headless so `engine/` can share it (D-075) | `frame_index_at()`, `adjacent_frame_time()`, `PTS_EPSILON_S` |
| `ui/video_timing.py` | Timestamp rate/readout helpers and pane timing mixin; re-exports the two `core/video_timing.py` selectors `bit_depth_of()` and `format_picture()` give resolution and depth; compact OSD is two lines, time · frame then picture (D-183). | `VideoTimingMixin`, `format_video_osd()`, `frame_interval_at_master()` (replaced `sync_tolerance_at_master()`) |
| `ui/video_overlay.py`, `ui/label_stamps.py` | Transparent current-frame tracking paint layer and bounded LRU dark-haloed `QPixmap` label stamp cache (`draw_haloed_label()`, shared with 2P `ROI names`, D-270); resolves each point once for both painting and "Fix Tracker" hit-testing (D-099). Draws the wheel under the tracking through `ui/wheel_overlay.py`, on its own layers so hiding points does not hide the wheel (D-113) | `PaintCanvas`, `OverlayTrack`, `ResolvedPoint`, `draw_haloed_label()`, `clear_label_stamp_cache()`, `set_wheel_source()`, `set_wheel_visible()` |
| `ui/video_grid.py` | N VideoPanes; persistent visibility; single `QGridLayout`; `_relayout()`; one or two strip panes are sized to their pictures through the layout's margins and column stretches (D-174), and `auto_enable_grid_for_multi_camera()` engages `2 × 2` Grid View automatically in `MainWindow` when `4+` cameras load unless overridden by `set_user_grid_mode()` (D-268). `reset_all_views()` is View → Fit All Videos (Ctrl+Shift+0), also a video tools button: every pane to 1.00×, no pan. Fix Tracker and marker/wheel placement are the grid's modes, so a pane built later joins them (D-099, D-112, D-113) | `add_pane()`, `remove_pane()`, `set_pane_visible()`, `visible_panes()`, `set_grid_mode()`, `set_user_grid_mode()`, `auto_enable_grid_for_multi_camera()`, `set_point_edit_mode()`, `set_point_edits()`, `set_marker_place_mode()`, `set_custom_markers()`, `set_reprojection_source()`, `set_wheel_source()`, `custom_marker_at()`; signals `grid_mode_changed`, `marker_clicked`, `custom_point_moved` |
| `ui/plot_pane.py` | Coordinator for linked pyramid plot rows, presentation, shared X/Y state, and navigator signal. The row stack lives in a `QScrollArea` (`_plot_scroll`); the one control strip below it holds the existing time-span editor and scrolls at compact widths (D-170). Never queries a pyramid: `update_plots()` requests a page from the worker and `_on_page_ready` installs the newest whole (D-201); `shutdown()` stops requests before the window's jobs stop | `load_channels()`, `set_window_duration()`, `set_cursor()`, `set_channel_y_mode()`, `update_plots()`, `shutdown()`, `every_row_drawn()`, `page_ready` |
| `ui/plot_header.py` | One compact plot and time-span control row (D-170) | `PlotHeader.insert_span_control()`, `PlotControlStrip` |
| `ui/plot_row.py` | One channel row's bounded envelope, retained sweep page, gutter, Y state, coverage, and close control. The close tool is transparent until its row is hovered or it has focus; `reveal_row_tools()` decides, the row menu has Hide (D-177) | `ChannelPlot`, `create_channel_plot()`, `apply_channel_palette()`, `fit_channel_y()` |
| `ui/plot_sweep.py` | Review/Sweep/Scope state and shared unit-converting logarithmic time-span control; `set_focus_target()` weakly names the pane that regains focus, avoiding a Qt/Python parent cycle (D-170) | `PlotPresentation`, `SweepWindowControl`, `SweepCurveItem` |
| `ui/plot_interactions.py` | Plot context actions, measurement, annotation, and gap interaction state | `PlotInteractionController` |
| `ui/axis_nav.py` | Per-axis zoom/reset controls and one-axis-at-a-time wheel semantics for a pyqtgraph canvas. **Reset goes to a range the owner declares**, never to auto-range — auto-ranging to the matched subset is what hid a bad fit | `AxisNav`, `NavigableViewBox`, `AxisNav.set_home_range()` |
| `ui/plot_overlays.py` | Bounded page-local overlay drawing and plot context menu helpers | `redraw_annotations()`, `redraw_measure_lines()` |
| `ui/plot_canvas_nav.py`, `ui/plot_crosshair.py`, `ui/plot_modes.py`, `ui/plot_group_canvas.py` | Cursor-anchored `Ctrl`+wheel zoom and middle/`Shift`+left horizontal pan (`PlotCanvasNavigator`), synchronized hover hairlines + inline value pills + on-canvas `Δt`/`Δy` measure badges (`HoverCrosshair`), sticky top pinned rows, and pyramid-backed `Grouped` (per-signal-group overlaid/raster bands), `Overlaid`, and 2D Viridis `Heatmap` modes (`PlotModeCanvas`) (D-252, D-254) | `PlotCanvasNavigator`, `HoverCrosshair`, `redraw_measure_callouts()`, `PlotModeCanvas`, `build_signal_group_bands()`, `toggle_channel_pin()` |
| `ui/pose_overlay_extras.py`, `ui/pose_suspects.py` | Registered 2D/reprojected skeleton limbs (solo-white / dual-pastel comparison), non-overlapping top-left overlay legend (`layout_overlay_legend()`), fading motion trails, low-likelihood point styling, 3× magnifier loupe, calibrated epipolar curves (`core/calibration.py::epipolar_curve`), and off-thread suspect-frame scan/jump via `MainWindow._run_job` (D-251, D-255, D-260) | `draw_2d_skeleton()`, `skeleton_comparison_colors()`, `layout_overlay_legend()`, `draw_overlay_legend()`, `draw_motion_trails()`, `style_point_by_confidence()`, `draw_epipolar_guides()`, `draw_magnifier_loupe()`, `epipolar_guides_for()`, `find_suspects_in_cache()`, `jump_suspect_frame()` |
| `ui/ethogram_bar.py` | Configurable `1`–`9` point/bout ethogram hotkeys, `Mark A–B Range` (`Shift+M`), and marker-to-marker navigation (`Alt+←`/`→`) routed through the command bus (D-250) | `EthogramBar`, `mark_ab_range()`, `jump_to_marker()` |
| `ui/panel_detachment.py`, `ui/roi_linking.py` | Non-modal multi-monitor detachment for 3D, Imaging, individual cameras, and secondary inspector pages (`PanelDetachment`, D-249); bidirectional 2P ROI mosaic ↔ plot row linking (`install_roi_linking()`, D-253) | `PanelDetachment`, `DetachedCameraWindow`, `PopOutInspectorWindow`, `bring_onto_screen()`, `install_roi_linking()`, `extract_roi_token()` |
| `ui/tracking_3d_pane.py`, `ui/tracking_3d_controls.py` | Current-pose XYZ projection from cached triplets; orbit/zoom/fit (`Top`, `Side`, `Front` snaps). All tools sit below the scene, aligned with the video tools and using their glyph helpers; there is no top band. Display opens a native popup like camera levels, with labeled skeleton, lines/tubes, numeric thickness and units. Footer height follows font/layout changes and reserves scrollbar height only when needed; very narrow panes retain horizontal access without collapsing videos (D-237). The independent registered `tracking.3d_point_labels` layer defaults to `False` (matching 2D `tracking.point_labels`, D-268) and is undoable and session-persisted, with the same action in View → Overlays and Display. `Tracking3DCanvas.render_scene(painter, w, h)` owns widget and snapshot painting (D-101). Hand-placed markers are rings; wheels are bars/rims (D-112, D-113) | `Tracking3DPane.set_readers()`, `reset_session_state()`, `set_cursor()`, `install_reprojection_action()`, `install_point_labels_action()`, `Tracking3DCanvas.render_scene()`, `set_point_labels_visible()`, `point_labels_visible`, `set_custom_point_source()`, `set_wheel_source()` |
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
| `ui/annotations.py` | Timeline point and range markers (`AnnotationStore`, `Marker`, `VideoFrame`, `marker_rows()`), re-exporting `core.annotation_io.write_marker_rows()` and `MARKER_COLUMNS`; UI list lives in `ui/changes_panel.py` (D-100) | `AnnotationStore`, `Marker`, `VideoFrame`, `marker_rows()`, `write_marker_rows()`, `MARKER_COLUMNS` |
| `ui/import_report.py` | ImportReportDialog — scrollable import stats + "Copy as text" (D-020). Takes `properties=` text and a title, so one dialog shows a source's properties then its import report, with or without an inspection (D-183) | `ImportReportDialog` |
| `ui/time_format.py` | TimeDisplayMode enum + format_time() — single formatting authority (D-020); the number policy: full stop, no grouping, made Qt's default locale at startup (D-173) | `TimeDisplayMode`, `format_time()`, `apply_number_locale()`, `format_number()` |
| `engine/import_preview_worker.py` | Bounded source prefix for the text import wizard; registered job (D-200) | `ImportPreviewWorker` |
| `ui/import_preview.py` | UI handoff from the bounded preview job to the import wizard | `start_preview()` |
| `ui/recovery_worker.py` | Registered launch-time recovery read, non-modal offer, and periodic untitled-session recovery writes | `start_recovery_check()`, `start_recovery_write()`, `RecoveryReadWorker`, `RecoveryWriteWorker` |
| `ui/tracking_3d_worker.py` | Registered 3D pose preparation and stale-result rejection (D-200) | `start_pose_preparation()`, `Tracking3DPrepareWorker` |
| `ui/point_edit_tool.py` | The "Fix Tracker" drag: hit test, grab, clamp, handles. `set_edit_mode()` makes markers draggable and emits `point_moved(PointMove)` — **it never writes the store itself** (D-099). `set_place_mode()` turns a left click into `marker_clicked(x, y)` for marker and wheel placement (D-112, D-113) | `PointEditMixin`, `point_at()`, `set_edit_mode()`, `set_place_mode()` |
| `ui/job_manager.py` | One owner for every background job: labels, watchdog, cancel, abandon-at-shutdown. `announce_after_s` keeps a job that usually ends within frames (a plot page) out of the status bar and Tasks panel unless it outlasts that; it is registered either way (D-201). **Every job goes through it** — a raw `QThread` in `src/` fails `tests/test_feedback_surface.py` (D-107) | `JobManager`, `Job`, `JobState`; reached through `MainWindow._run_job` |
| `ui/feedback/notifications.py` | One message shown, the rest queued behind it (D-107). A sticky message is never displaced; a transient success never holds up a failure, and never queues behind another success — only the newest one is kept (D-134). Waiting count shown; optional `on_dismiss` callback distinct from named action (D-118) | `NotificationStrip.show_success/show_warning/show_error()`, `clear()`, `clear_all()`, `pending_count` |
| `ui/app_settings.py` | The one place the `QSettings` store is opened, in `QSettings.defaultFormat()` so the test and screenshot sandboxes reach it (Phase 9 F-36) | `app_settings()` |
| `demo.py`, `demo_scene.py` | Self-contained 4-camera calibrated 3D-to-2D demo (`avialsync demo`): quadrupedal 3D mouse gait (9 tracked forelimb + head keypoints plus diagonally synced untracked hindlimbs & tail) across a solved 11-rung `Horizontal Ladder` prop (`pose-3d/Horizontal Ladder_prop.toml`, stance paws at `Z = 0 mm`), projected through 4 multi-angle `CameraModel`s (`pose-3d/calibration.toml`: CFR, `+1.234 s` offset, `3600 ms/h` drift, and VFR) into un-dotted `640×360` `.mp4` clips and 4 editable `overlay2d` CSVs (`pose_camera_*.csv`, `Fix Tracker` & `Show Original Tracking` enabled out of the box) alongside 6 plotted sensor/ephys channels (`DEMO_CHANNEL_COUNT = 6`) (D-268) | `ensure_demo_data()`, `load_demo()`, `DemoLaunch`, `DemoData`, `DEMO_VIDEO_COUNT`, `DEMO_CHANNEL_COUNT`, `demo_cameras()`, `DemoCameraRenderer`, `ensure_demo_rig_files()` |
| `ui/demo_splash.py`, `ui/demo_splash_canvas.py`, `ui/demo_splash_layout.py` | Non-modal `Welcome to Demo Mode` workspace guide popup opened only from `DemoLaunch` (`avialsync demo` / `Try the demo session`, skipped under `--smoke-test`): live window grab (waiting for async 3D pose preparation when `_pose_3d_sources` is non-empty) + normalized 11-region bounds (`Side Menu`, `Video Panes`, `3D Pose View`, `Marks & Video Tools`, `Plotting Area`, `Channel Scales`, `Time Span & Modes`, `Data Streams & Marks`, `Status Bar`, `Timeline Scrubber`, `Cache & Tasks`), collision-free monotonic Bezier arrow callouts with hover/keyboard spotlighting, and Read the Docs button (`project_urls()["Documentation"]`) (D-259, D-268) | `DemoSplashDialog`, `DemoAnnotatedCanvas`, `DemoModeBadge`, `show_demo_splash()`, `capture_demo_regions()`, `plan_demo_canvas()`, `demo_workspace_ready()` |
| `ui/design_tokens.py` | Phase 9 spacing, type, density, and button roles; uses Qt font and icon APIs, no stylesheet (D-168) | `SPACE`, `spacing()`, `TypeRole`, `ControlRole`, `apply_type_role()`, `apply_role()` |
| `ui/icon_glyphs.py` / `ui/icons.py` | Original AGPL interface glyphs and palette-aware SVG re-inking (D-169) | `GLYPHS`, `set_svg_icon()` |
| `ui/recovery.py` | App-data recovery snapshot and a fingerprint of the last dismissed offer. Dismiss preserves the snapshot and suppresses that state on later launches; changed work gets a new offer (D-118). The snapshot is always written; only the launch-time bar is a preference, and File → Recover Unsaved Work reaches the snapshot without it (D-133) | `write_recovery()`, `pending_recovery()`, `dismiss_recovery()`, `clear_recovery()` |
| `ui/feedback/text_dialog.py` | The one modal for text the user asked to see — scrolling, selectable, copyable. Replaced five ad-hoc `QMessageBox`es that disagreed about both (D-107) | `TextDialog`, `show_text()` |
| `ui/feedback/error_presenter.py` | Typed exception → title + cause + named recoveries. `ExportError` is the newest entry; the enumeration test fails if a `core/errors.py` type has no presenter | `present()`, `presentation_for()`, `PresentedError`, `Recovery` |
| `ui/ui_heartbeat.py` | Measures UI-thread stalls and reports them | `UiHeartbeat` |
| `engine/display_pipeline.py` | Windows the declared bit depth on the decode thread (WP-9, D-093). **`to_display_array` guarantees a C-contiguous array** — PyAV returns a strided view into a padded plane, which `QImage` cannot borrow (D-102) | `to_display_array()`, `probe_format()`, `build_lut()`, `DisplayLevels`, `SourceFormat` |
| `logging_setup.py`, `ui/feedback/startup_error.py` | Console-logging configuration (level + logger prefix, each distinct message once, D-103; `AVIALSYNC_LOG_LEVEL`, `AVIALSYNC_LOG_ALL`), `ensure_standard_streams()` fallback to `<cache_root>/logs/startup.log` when `console=False` sets `sys.stdout`/`sys.stderr` to `None`, and startup crash logging + diagnostic dialog | `configure_logging()`, `ensure_standard_streams()`, `startup_log_path()`, `report_startup_failure()`, `DedupeFilter` |
| `ui/pane_proportions.py` | Holds each splitter pane's share of the window across a resize; first-run defaults are ratios, not pixels. `MainWindow._apply_empty_layout` pins the plots and Data Streams to their minimum while nothing is loaded and restores the held ratios with the first recording; `save_geometry` never saves that empty layout (D-127) | `PaneProportions`, `fractions()`, `distribute()` |
| `ui/recent_files.py` | Recent-session list in QSettings — kept out of `core/` (rule 2) | `add_recent()`, `get_recent()`, `clear_recent()` |
| `ui/offsets_panel.py` | Stub — offset editing stays in `VideoInfoWidget.offset_spin`; not filled by D-020 | — |
| `ui/readout_panel.py`, `ui/readout_widgets.py`, `ui/channel_tree.py` | Unified signal grouping across `Sources` (`active/total` badges + dense/hidden auto-collapse), `Plots`, and `Values`: `ReadoutPanel` displays only visible channels grouped into collapsible sections (`> 6`-channel banks summarize `μ [min…max]` by default without raw `[sample_idx]` sidebar noise), pools single-source flat rows in place across visibility toggles while deferring rebuilds when hidden (D-268), and provides camera frame/time, Δ measurement, and copyable `Text view…` summary (D-254) | `channel_tree_paths()`, `compact_channel_label()`, `update_sources()`, `set_cursor()`, `set_camera_frame_records()`, `textual_summary()`, `display_region_stats()`, `show_delta()` |
| `ui/message_panel.py` | `Log` inspector page: read-only messages the rig recorded, mapped to master time (D-078, D-257). Never merge with `annotations.py`. Filtering hides rows; rebuilding them cost 51-87 ms per keystroke at `MAX_MESSAGES`. `_display_names` extends a source label with parent directories only when two sources share a file name, as two record nodes of one session do (D-085) | `MessageStore`, `MessagePanel`, `MappedMessage` |
| `ui/tick_style.py` | Shared `QProxyStyle` painting crisp `system_accent` checkmarks across menus, checkboxes, trees, and tables in `System`, `Dark`, and `Light` themes without QSS (D-257) | `accent_tick_color()`, `install_accent_tick_style()` |
| `ui/theme.py` | QPalette + system/dark/light appearance, and the **only** home for a colour literal (D-079, D-106). Imports no pyqtgraph | `apply_theme()`, `load_saved_theme()`, `current_preference()`, `THEME_SYSTEM/DARK/LIGHT`, `system_is_dark()`, `system_accent()`, `on_surface()`, `neutral_on_canvas()`, `evidence_color()`, `status_color()`, `marker_color()`, `loop_pin_color()`, `plot_colors()`, `playhead_color()`, `trace_color()`, `coverage_color()`, `follow_palette()`, `set_bold()`, `set_font_family()` |
| `ui/plot_theme.py` | Applies the live palette to pyqtgraph objects, which do not participate in Qt's palette system (D-106) | `apply_canvas_palette()`, `apply_plot_item_palette()`, `gap_marker_pen()`, `measure_pen()` |
| `ui/splitter.py` | Pane splitter whose boundary is marked along its whole length, not by a 16 px grip in the middle (D-106). Paints inside Qt's handle; no metric changes | `PaneSplitter` |
| `ui/import_wizard.py` | CSV import dialog | `ImportWizard` |
| `ui/diagnostics.py` | Startup probe (hardware-decode support, disk speed) — async daemon thread | `run_startup_diagnostics()`, `probe_hwdec()` |
| `ui/controllers/drop_controller.py` | Drag/drop intake, drop scan, candidate routing (D-066) | `drop_event()`, `start_drop_scan()`, `route_import_candidate()` |
| `core/source.py` | Plugin API v2 ABCs (`PLUGIN_API_VERSION = 2`, D-220): `TimeSeriesSource`, `VideoSource`, `ImagingSource` (D-190), and `SessionSource` for folder layouts (D-068) with optional `scan_together` (D-208) and `find_partner()`; all four name and configure themselves via `_Nameable` (`settings()`/`configure()`). `ChannelInfo.trigger` / `trigger_for` declares trigger wiring; `SessionLayout.warnings` carries what a scan could not lay out (D-085); `TimeSeriesSource.pose_roles()` offers direct-import 2D/3D uses (D-132) | `PLUGIN_API_VERSION`, `ImagingSource`, `SessionSource`, `SessionLayout`, `SessionItem`, `ChannelInfo`, `VideoSource.exact_time_mapping()` |
| `ui/controllers/cache_controller.py`, `ui/source_records.py` | File → Cache: delete this trial's cache, all cache, or trim unused entries to 10 GB / 30 days; deletion closes and restores a loaded trial (preserving `item_labels`, `coverage_groups`, `declared_epochs`, `trial_epochs`, and session-declared `loader_id` classes via `explicit_timeseries_loader_for()`), while trim protects it without reimporting (D-160, D-199, D-270) | `delete_trial_cache()`, `delete_all_cache()`, `trim_cache()`, `show_cache_folder()`, `explicit_timeseries_loader_for()` |
| `ui/controllers/timebase.py` | Master zero's placements and the time display mode: `SessionTimebase` (base offsets, declared source epochs, trial spans, mode) held as `window.timebase`, plus the adopt/declare/publish/trial/time-mode functions behind MainWindow's delegators. Reads no private window field (D-248) | `SessionTimebase`, `declare_base_offset()`, `publish_session_epoch()`, `set_time_mode()` |
| `ui/controllers/appearance.py` | Window title with Qt's modified marker, saved-state marking, and the theme/font-size menu handlers; the menu groups are passed in, so it reads no private window field (D-248) | `update_window_title()`, `mark_session_saved()`, `cycle_theme()` |
| `ui/controllers/proxy_controller.py` | Proxy generation for the selected camera as a registered job; JobManager alone holds the worker (D-248) | `generate_proxy()`, `on_proxy_finished()`, `on_proxy_error()` |
| `ui/controllers/point_edit_controller.py` | Fix Tracker mode, finished drags as undoable commands, locating/revisiting/restoring a correction from the `Edits` panel (`ChangesPanel`). Persistence stays in `corrections_controller` (D-248) | `toggle_point_edit_mode()`, `locate_correction()`, `revisit_change()` |
| `ui/controllers/identity_review.py` | The Fix Identities dock: building and wiring it, applying/removing a swap at the playhead, new groups, debounced braid jobs, and the identity lane. What it shows is `identity_view`; persistence is `identity_controller` (D-248) | `open_identity_panel()`, `refresh_identity_panel()`, `refresh_identity_lane()` |
| `ui/controllers/alignment_controller.py` | Alignment by hand and by evidence: one-frame nudges, alignment badges, trigger evidence files and their read jobs, camera re-mapping with drift, trigger restore on session load, and opening the wizard (D-248) | `nudge_alignment()`, `open_trigger_evidence()`, `open_sync_wizard()` |
| `ui/controllers/sources_controller.py` | Loaded sources after import: removing a video or sensor, re-mapping a sensor, channel/group/tracking/video visibility as undoable commands, and which camera an untargeted action means (`focused_video_path`) (D-248) | `on_video_remove_requested()`, `on_sensor_mapping_changed()`, `focused_video_path()` |
| `ui/window_wiring.py` | Construction-time signal wiring moved verbatim from `MainWindow.__init__`: annotations, the Sources sidebar, transport/toolbar/pane gestures. Order is load-bearing where two slots share a signal (D-248) | `connect_annotations()`, `connect_sources()`, `connect_transport_and_panes()` |
| `ui/controllers/session_controller.py` | `.avv` save/load/restore, geometry, autosave, recent files. Also the recovery snapshot's UI side: `note_pending_recovery()` holds what a launch found, `offer_pending_recovery()` posts the opt-in bar, `recover_unsaved_work()` is the File command, `forget_pending_recovery()` drops the held offer beside every `clear_recovery()` (D-133) | `build_session_state()`, `restore_session()`, `start_session_save()` |
| `ui/controllers/export_controller.py` | Snapshot, data slice, video clip, annotations, region stats. A clip's A/B loop is mapped onto each camera's clock before trimming | `export_snapshot()`, `start_data_export()`, `start_region_stats()` |
| `ui/snapshot_capture.py` | UI-thread capture for the snapshot figure (D-101): cameras rendered as their panes draw them at one shared scale and placed by grid position, letterbox left empty, zoom readout moved to the caption (D-209), the 3D pose re-projected, and the active plot presentation captured in full — sticky pinned rows + whole scrollable stack in `Stacked` mode, or `PlotModeCanvas` in `Grouped`/`Overlaid`/`Heatmap` modes (D-252) | `capture_figure()`, `capture_pane_figure()`, `capture_video_tile()`, `capture_plot_image()`, `plot_aspect()` |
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
| `loaders/hdf5_io.py` | Shared read-only HDF5 opener combining `locking=False` (for read-only network/external shares) with a 128 MiB raw-data chunk cache (`rdcc_nbytes`) across NWB, generic HDF5 imaging, AOL microscope, and zebrafish loaders (D-270) | `open_readonly_hdf5()`, `DEFAULT_HDF5_RDCC_NBYTES` |
| `loaders/nwb_stack.py` | Opens an NWB image series in the 2P viewer and slices one raw plane per request, including from Zarr and DANDI streams, populating full-field `roi_boxes` and polygon `roi_contours` when a matching `PlaneSegmentation` sits on the same `imaging_plane` (`plane_rois_for_series()`) (D-190, D-270). A photon series' third frame axis is depth (asks `z`), never channels | `NWBStackSource` |
| `loaders/nwb_session.py` | Lays out an NWB file, Zarr store or DANDI link as a session: time series and each imaging series, plus local external videos; every item on the file's reference time | `NWBSessionSource` |
| `loaders/zebrafish_format.py`, `loaders/zebrafish_inspect.py`, `loaders/zebrafish_session.py` | Read-only discovery and session layout for zebrafish freely-swimming behavior and 2P calcium imaging + tail-tracking folders (single experiment, standalone `.hdf5`/`_preprocessed_data.h5`, or multi-experiment parent/multi-drop folders joined sequentially back-to-back on one shared timeline, rebasing cross-day drops `> 86,400 s` apart via `align_cross_day_drop()`, and numbering multi-plane Z-stacks chronologically as `Plane 1/N`) (D-270) | `ZebrafishSessionSource`, `inspect_experiment()`, `zebrafish_child_experiments()`, `align_cross_day_drop()`, `is_curated_roi_csv()`, `read_pandas_block_column()`, `paint_interval_grid()` |
| `loaders/zebrafish_video.py`, `loaders/zebrafish_pose.py`, `loaders/zebrafish_tracking.py`, `loaders/zebrafish_behavior_chunks.py`, `loaders/zebrafish_imaging.py`, `loaders/zebrafish_roi.py` | HDF5-timestamped single/joined MP4 video (`ZebrafishVideoSource`, `"Video (HDF5 Timestamps)"`), per-part resolution-aware multi-fish 2D midline pose (`ZebrafishPoseSource`, `"2D Midline Tracking (HDF5)"`, `shown=True`), clock-grouped behavioral/column-chunked 300 Hz tail/25 Hz stimulus & bout grid traces + log messages (`ZebrafishBehaviorSource`, `iter_behavior_channel_groups()`, including PyTables `datetime64[ns]` `*_absolute` blocks), 2-channel motion-corrected 2P + live Cellpose `F(t)` mask overlay with polygon `ImagingMetadata.roi_contours` (`ZebrafishImagingSource`), and concise `z<N>_roi<unit_id>` plane-linked calcium traces with curated `plane,cell_id` CSV filtering (`ZebrafishROISource`) (D-270) | `ZebrafishVideoSource`, `ZebrafishPoseSource`, `ZebrafishBehaviorSource`, `iter_behavior_channel_groups()`, `ZebrafishImagingSource`, `ZebrafishROISource` |
| `loaders/open_ephys_format.py` | What neo does not model: recording discovery (`structure.oebin`), the software-time epoch, and the rig UTC offset derived from the local session directory name (D-070). Also reads event **prose**, which neo models badly — per-stream timestamp rule, and `"U"`/`"S"` text alike (D-085) | `find_recordings()`, `anchor_epoch()`, `recording_utc_offset()`, `stream_folder_names()`, `read_messages()`, `event_stream_defects()`, `EventStreamDefect` |
| `loaders/open_ephys_legacy.py` | The **original** `.continuous` format's `messages.events`, which neo filters out by name and never implements. Plain ASCII, no 1024-byte header. **Traps:** the rate comes from the `start time:` line, never the 1 MHz `Software time:` one; times are `stamp / rate` with no rebasing on the first sample, matching neo's `_segment_t_start` (D-085) | `is_legacy_recording()`, `read_messages()`, `MESSAGES_NAME` |
| `loaders/open_ephys_session.py` | Lays out a record-node tree plus the cameras beside it on one acquisition clock (D-068) | `OpenEphysSessionSource`, `parse_filename_time()` |
| `loaders/video_standard.py` | Standard PyAV video source: fast extension + stream probing, cached PTS table, and capture sidecar (`frame_number,timestamp` and AOL relative-time) exposure timing + dropped-frame accounting (D-072, D-075, D-202) | `VideoStandardLoader`, `RecordedFrames`, `read_frame_timestamps()`, `read_aol_relative_times()` |
| `core/ux_commands.py` | Headless inverse-carrying commands for compound edits, configured ethogram slots, physical-space pose mappings, and plot view/pin state (D-267) | `BatchCommand`, `SetEthogramSlotsCommand`, `SetPhysicalPoseMappingCommand`, `SetPlotViewStateCommand` |
| `ui/alignment_nudge.py`, `ui/sync_live_preview.py` | Sample-step alignment nudging when only a sensor is loaded, and reversible live timeline preview for unaccepted `SyncWizard` proposals without mutating `SessionDocument` or `SyncProvenance` (D-267) | `sensor_sample_step()`, `nudge_sole_sensor()`, `apply_live_preview()`, `restore_live_preview()`, `is_preview_active()` |
| `ui/changes_panel_helpers.py`, `ui/ethogram_dialog.py`, `ui/prop_rename.py` | Inline `Edits` marker label/comment/span/3D-name editor and batched deletion, session-persisted `1`–`9` point/bout/mutual-exclusion ethogram configuration, and physical prop renaming across `_prop.toml` sidecars and selections (D-267) | `build_marker_editor()`, `apply_marker_editor()`, `delete_changes_batch()`, `EthogramConfigDialog`, `PropRenameDialog`, `rename_saved_prop()` |
| `ui/point_edit_actions.py`, `ui/imaging_projection.py` | `Fix Tracker` context-menu actions (`NaN`, missing-point placement, revert, linear gap interpolation, `Visible body parts`); off-thread 2P `Mean`/`Max`/`Std` temporal projections, `float32` range probing, `All ROIs` contours, level window readouts, and `µm` scale bar (D-267) | `add_pose_proofreading_actions()`, `place_missing_point()`, `set_point_to_missing()`, `interpolate_point_edits()`, `ProjectingImagingReadWorker`, `PROJECTION_MODES`, `compute_scale_bar()` |

---

## Architecture Rules (violations = rejected PR)

All **17 architecture rules** (master clock, headless `core/`, non-blocking UI thread, decimation pyramid, plugin ABCs, `pts <= t` frame selection, per-user cache, evidence-based sync, benchmarked timing, never-block/always-inform, `MainWindow._run_job`, `error_presenter`, registered overlays, undoable command bus, single `QAction`/schema authority, worker-side high-bit-depth LUT, and accessibility/i18n build gates) live in `AGENTS.md` §Architecture rules and are binding without exception.

---

## Signal Wiring Map

All connections established during `MainWindow` construction unless noted: its `__init__` runs
the `_init_*` phases in order, and the pure wiring blocks are in `ui/window_wiring.py`.

### Sidebar → MainWindow → subsystems

| Signal | Handler / Target |
|---|---|
| `sidebar.open_video_requested` | `_open_video()` |
| `sidebar.open_sensor_requested` | `_open_data()` |
| `sidebar.video_offset_changed(path, offset)` | `_select_video` + `_on_video_offset_changed` → `video_grid.set_offset` |
| `sidebar.video_mapping_changed(path, offset, drift)` | `_on_video_mapping_changed` |
| `sidebar.video_remove_requested(path)` | `_on_video_remove_requested` → `video_grid.remove_pane` + `sidebar.remove_video` |
| `sidebar.video_visibility_changed(path, bool)` | `_on_video_visibility_changed` (undoable command → `video_grid.set_pane_visible`) |
| `sidebar.sensor_remove_requested(path)` | `_on_sensor_remove_requested` → `plot_pane.remove_channels` + `sidebar.remove_sensor` |
| `sidebar.sensor_mapping_changed(path, offset, drift)` | `_on_sensor_mapping_changed` |
| `sidebar.channel_remove_requested(path, ch)` | `_on_channel_remove_requested` → `plot_pane.remove_channel(ch)` |
| `sidebar.channel_visibility_changed(path, ch, bool)` | `_on_channel_visibility_changed` → `plot_pane.set_channel_visible(ch, bool)` |
| `sidebar.channel_group_visibility_changed(path, chs, bool)` | `_on_channel_group_visibility_changed` |
| `sidebar.tracking_visibility_changed(path, kind, bool)` | `_on_tracking_visibility_changed` |
| `sidebar.grid_mode_changed(bool)` | `video_grid.set_grid_mode` (direct) |

### Transport / ViewToolbar → Player → subsystems

| Signal | Handler |
|---|---|
| `transport.play_toggled(bool)` | `player.set_playing(bool)` |
| `transport.seek_requested(t, exact)` | `player.seek(t, exact)` |
| `transport.rate_changed(float)` | `player.set_rate(float)` |
| `transport.frame_step_requested(int)` | `player.step_frame(int)` |
| `transport.ab_loop_changed(t_in, t_out)` | `player.set_ab_loop` AND `_on_ab_loop_changed` (readout stats) |
| `transport.jump_requested(float delta)` | `_on_jump_requested(delta)` → `player.seek(t + delta, exact=True)` |
| `transport.marker_move_requested(idx, t0, t1)` | `annotation_store.set_span` |
| `view_toolbar.flag_requested` | `_on_annotate_requested()` (Snapshot, Fit All Videos, Fullscreen, Fix Tracker, Add 3D Marker bind directly to live menu `QAction`s via `ActionButton`) |
| `video_grid.pane_right_clicked(path, QPoint)` | `_on_pane_right_clicked` → context menu: overlays / levels / detach / fullscreen / snapshot / properties / copy frame info |
| `plot_pane.annotate_at_requested(float t)` | `_on_annotate_at_requested(t)` → `annotation_store.add_point(t, ...)` |

### PlotPane / Player → downstream

| Source | Target |
|---|---|
| `plot_pane.visible_sources_changed(readers)` | `readout_panel.update_sources(readers, _channel_units)` (visible channels only, D-254) |
| `video_grid.marker_clicked(path, x, y)` | `MainWindow._on_marker_clicked`: a wheel being placed or checked takes it (`wheel_controller.on_clicked` returns True), otherwise `custom_marker_controller.on_clicked` (D-112, D-113) |
| `WheelView.observe` | `MainWindow._on_wheels_changed` → `wheel_display.refresh` (views + Wheel page); `WheelView` reads the shared `PropStore`, and files are queued through `PropsApp.persist` from the mutation target, never by an observer |
| `plot_pane.measure_changed(t_a, t_b)` | `readout_panel.show_delta(t_a, t_b, panes)` (`measure_cleared` → `readout_panel.clear_delta`) |
| `plot_pane.channel_close_requested(channel)` | `_on_plot_channel_close_requested(channel)` → undoable channel hide |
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
| `sidebar.video_badge_clicked(path)` | `_select_video(path)` + `_show_video_properties(path)` |
| `sidebar.sensor_badge_clicked(path)` | `_show_sensor_properties(path)` |
| `sidebar.sensor_report_requested(path)` | `_show_import_report(path)` → `ImportReportDialog` |
| `VideoPropertiesPanel.copy_requested` | copies `as_plain_text()` to clipboard |
| `SensorPropertiesPanel.copy_requested` | copies `as_plain_text()` to clipboard |

### Import pipeline (D-020, D-046, D-200)

```
import_controller.start_data_import(path)
  → ImportPreviewWorker (registered job) → ImportWizard (non-blocking prefix preview)
  → ImportWorker (registered job via MainWindow._run_job)
      finished(path, cache_dir, channels, bounds, inspection: SourceInspection)
        → overlay2d / pose3d roles route to register_tracking_source(); sensor channels go to plot_pane.load_channels()
        → _update_bounds(t0, t1) + sidebar.add_sensor(path, channels)
        → sidebar.set_sensor_inspection(path, inspection)   # populates quality badge
        → MainWindow._inspections[path] = inspection        # persisted in .avv (schema v15)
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
`QWidget { background-color: ... }` in QSS applies to custom surfaces (`VideoSurface`) too, painting over the rendered frame.  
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
Without it, ancestor QSS may bleed through and paint over `VideoSurface` even when no bare `QWidget` selector exists.  
**Fix:** `VideoPane` calls `setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)` in `__init__`, and `VideoSurface` sets `WA_OpaquePaintEvent`. Do not remove these.

### 7. Drive MasterClock from `time.perf_counter()` — never accumulate timer intervals or use `time.monotonic()`
QTimer fires late under UI load, so accumulating intervals drifts; on Windows, `time.monotonic()` uses `GetTickCount64` (`15.625 ms` steps), quantising 60 Hz playback ticks (`0, 0, 31 ms`).  
**Fix:** `delta = now - self._last_tick` where `now = time.perf_counter()` (see also trap **0d**).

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
32 rows), on the same UI thread that must call `paintEvent()` for every video pane. Repainting on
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

### 11. Annotation mutations must go through `AnnotationStore` methods
`AnnotationStore.markers` returns `list(self._markers)` — a copy — so edits to it are lost, while reaching into `_markers` directly from outside skips `marker_relabelled` / `marker_moved` signals and undo recording.  
**Fix:** Mutate markers exclusively via `AnnotationStore.set_label()`, `set_span()`, `insert()`, `remove()`, and `remove_indices()`.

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
stale label. The method takes the caller's `time.perf_counter()` value and must never sample the clock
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
- **Channel labels avoid path separators, and cache stems percent-encode.** The schema suggests
  `"{roi}/{column}"`; `_safe_label` strips reserved filename characters and joins with `_` (`{roi}_{column}`)
  so channel IDs stay clean across OSes, while `core/channel_store.py::safe_channel_stem()` also
  percent-encodes arbitrary channel IDs on disk.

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

### 17. Annotation schema — per-video frame records and palette-live colours

**`Marker` (in-memory, `ui/annotations.py`):**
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
    color_index: int = 0  # resolved live against the active palette via `.color`
    video_frames: list[VideoFrame] = dataclasses.field(default_factory=list)
```

**`MarkerEntry` (session file, schema v3–v15):**
```json
{
  "t_start": 1.5, "t_end": null, "label": "stance",
  "video_frames": [
    {"path": "/cam/left.mp4", "frame_index": 45, "media_timestamp": 1.5}
  ]
}
```

**Single authorities:**
- `VideoGrid.frame_records_at(t_master)` computes per-pane records (`ethogram_bar.frames_at` / `MainWindow` converts to `VideoFrame` — no fps/time_map logic anywhere else).
- `core/annotation_io.py::write_marker_rows` and `MARKER_COLUMNS` (`label, comment, t_master, video_path, frame_index, media_timestamp`) own CSV serialization and provenance for both `AnnotationStore.export_csv` and `ChangesExportWorker`.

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

---

## Run Commands

Always prefix project commands with `conda run -n <env>` (`avialsync` on this macOS checkout, `avialview` on some Windows checkouts — verify per `AGENTS.md` §How to run things). See `AGENTS.md` for full setup, test, lint, type-check, and screenshot commands, plus release preflight:

```bash
conda run -n <env> python tools/prepare_release.py <version> --dry-run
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
| `J` | Shuttle reverse across `0.25×`–`8×` (starts at `-1×` or steps rate; D-250, D-267) |
| `K` | Pause and reset shuttle direction to forward (via `transport.play_toggled(False)`) |
| `L` | Shuttle forward across `0.25×`–`8×` (starts at `1×` or steps rate; D-250, D-267) |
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
| `Ctrl+S` / `Cmd+S` | Save Session in place (`StandardKey.Save`) |
| `Ctrl+Shift+S` / `Cmd+Shift+S` | Save Session As… (`StandardKey.SaveAs` / `Ctrl+Shift+S`; D-267) |
| `Ctrl+O` / `Cmd+O` | Open Session… (`StandardKey.Open`) |
| `Ctrl+Shift+O` / `Cmd+Shift+O` | Open Folder… (D-267) |
| `Ctrl+Shift+V` | Open Videos… |
| `Ctrl+Shift+D` | Open Sensor/Ephys Data… |
| `Ctrl+E` | Export Snapshot (single QAction authority) |
| `Ctrl+Q` / `Cmd+Q` | Quit (`StandardKey.Quit`, `QuitRole`) |

---

## Performance Budgets

Authoritative performance budgets live in `BLUEPRINT.md` §Performance budgets and are asserted without per-test multipliers in `tests/benchmarks/` (`pytest --benchmark-only` on the target engineering machine; GitHub Actions runs correctness gates only, D-023, D-029).

The pyramid builder creates the 16× level from raw data, then derives 256× and
4096× levels from the preceding min/max envelopes. This preserves exact envelopes
while avoiding repeated full-resolution passes. Coarse gap masks OR-reduce raw gap
evidence into parent buckets (`_aggregate_gap_mask`) so short raw gaps are never lost
under decimation. The raw gap scan is chunked to avoid a large temporary
timestamp-difference allocation.
