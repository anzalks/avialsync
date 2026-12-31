# Changelog

Notable changes to AvialSync, newest first. Each entry summarises the commits between two release
tags; the reasoning behind each change is in `DECISIONS.md` under the decision numbers given, and the
full history is in git. Versions follow the tags in the repository.

## Unreleased

## 0.1.21 — 2027-01-01

### Added
- **Imaging pan toggle, optional `ROI names` checkbox, and video `Tracking points` toolbar switch (`D-270`):** `ImagingFrameView` (`ui/imaging_frame_view.py`) adds a checkable `Pan imaging view` glyph button beside `Reset zoom` on its zoom strip (`OpenHand`/`ClosedHand` cursor while zoomed in, left-drag panning without triggering ROI-click seeks, and `Escape` exit), `ImagingControls` (`ui/imaging_controls.py`, `ui/imaging_projection.py`) adds an optional `ROI names` checkbox beside `All ROIs` (unchecked by default so dense segmentation contours stay unobstructed until enabled), and `ViewToolbar` (`ui/view_toolbar.py`, `ui/menus/view.py`) binds a `Tracking points` `ActionCheckBox` directly to the live `View → Overlays → Tracking points` (`tracking.points`) `QAction`.
- **Shared headless interval-grid sampling, 2D ROI contour tracing, lock-free chunk-cached HDF5 I/O, and NWB `PlaneSegmentation` polygon ROI contours (`D-270`):** `core/interval_series.py` (`strictly_increasing_indices`, `sample_interval_grid`) provides rate-capped uniform step-grid sampling for binary and valued interval series across `NWBLoader` and `ZebrafishBehaviorSource`, and `core/imaging_rois.py` (`trace_mask_contour`, `extract_label_mask_rois`, `extract_cropped_mask_rois`, `paint_roi_values_on_lut`) provides format-neutral bounding-box, simplified polygon boundary contour, and vectorized fluorescence LUT painting across `NWBStackSource`, `NWBRoiGridSource`, and `ZebrafishImagingSource`. `loaders/hdf5_io.py` (`open_readonly_hdf5`) unifies `locking=False` read-only file access and a 128 MiB raw-data chunk cache across NWB, generic HDF5 imaging, AOL microscope, and zebrafish HDF5 loaders, while `JoinedVideoSource` (`loaders/joined_parts.py`, `engine/segmented_media.py`) generalizes per-part HDF5 hardware frame-timestamp bindings and `probe_video_dimensions()`.
- **Built-in zebrafish behavior and two-photon session scanner, HDF5-timed single/joined MP4 video, multi-fish 2D midline overlays, and 2-channel Cellpose ROI polygon overlays (`D-270`):** `ZebrafishSessionSource` (`loaders/zebrafish_session.py`) lays out single experiment directories, standalone `.hdf5` / `_preprocessed_data.h5` containers, and multi-experiment parent or multi-selected folders (placing experiments sequentially back-to-back with `SessionLayout.segments` trial markers while joining videos, 2D pose, and behavioral traces onto shared streams, and aligning cross-day drops `> 86,400 s` apart to session start with a warning instead of opening a multi-month timeline span). `ZebrafishVideoSource` (`loaders/zebrafish_video.py`, `"Video (HDF5 Timestamps)"`) binds per-frame Unix timestamps from `<video_stem>.hdf5:/timestamps` or `/repeat<RR>/raw_data/freely_swimming_full_movie_timestamps` through `exact_time_mapping()` and joins multi-trial MP4s in the per-user cache via `SegmentedReader` while offering `*_background_movie.mp4` skipped by default. `ZebrafishPoseSource` (`loaders/zebrafish_pose.py`, `"2D Midline Tracking (HDF5)"`) converts normalized arena coordinates, heading angles, and egocentric midline offsets into articulated multi-fish 2D spine overlays (`ChannelInfo.shown = True`) using each trial's own video dimensions. `ZebrafishBehaviorSource` (`loaders/zebrafish_tracking.py`, `loaders/zebrafish_behavior_chunks.py`) streams freely-swimming posture metrics, 300 Hz `tail_tip_deflection` traces (including PyTables `datetime64[ns]` `time_absolute` blocks from `all_tail_data_pandas`), 25 Hz uniform `stimulus_information` step grids and `sparse_events` trigger channels, swim-bout activity grids (`interpolated_data` or `all_bout_data_pandas` `start_time_absolute`/`end_time_absolute`), and `experiment_information.txt` / `.elabftw_experiment_ids.json` / Panda3D stimulus-script `Log` notes. `ZebrafishImagingSource` and `ZebrafishROISource` (`loaders/zebrafish_imaging.py`, `loaders/zebrafish_roi.py`) open chronologically numbered `Plane 1/N` (`repeat<RR>_tile<TTT>_z<ZZZ>_<WWW>nm`) Z-planes as 2-channel stacks (`2P Motion-Corrected` or `2P Time-Averaged` fallback on Channel 0 plus live Cellpose ROI `F(t)` mask painting on Channel 1, with unregistered `raw_data` offered skipped by default), draw clickable polygon `ImagingMetadata.roi_contours` in `ImagingPane` (`All ROIs` enabled by default), link concise `z<N>_roi<unit_id>` traces bidirectionally to their owning Z-plane (`ui/roi_linking.py`), and apply UTF-8/BOM `plane,cell_id,...` curated ROI CSVs (`10000 + cell_id`) for default trace visibility while suppressing generic `CSVLoader` claiming on ROI metadata tables.

### Fixed
- **Cold startup latency, planar 2P `compose()`, haloed text-label pixmap caching, and imaging cursor benchmark compatibility (`D-270`):** `visual_operant_detectors.py`, `optical_prop_kinematics.py`, `roi_calibration.py`, and `dandi_open.py` defer `scipy.signal`, `scipy.ndimage`, `scipy.fft`, `scipy.optimize`, and `DANDILinkWorker` imports until first use while `plugin_controller.seed_plugin_menu` (`ui/menus/file.py`) seeds `File → Plugins` without blocking `MainWindow.__init__()` on background plugin discovery, cutting cold startup from ~2.8 s to ~1.5 s. `imaging_display.compose` (`core/imaging_display.py`) accumulates planar `[0..255]` channel buffers with SIMD `np.fmax`/`np.fmin` NaN clamping and shares identical byte planes across channels (halving 2-channel 15-frame moving-average render time from ~10.8 ms to ~5.4 ms). `ui/label_stamps.py` (`draw_haloed_label`) caches pre-rendered dark-outlined `QPixmap` label stamps for `PaintCanvas._draw_point_label` and `draw_imaging_overlays` (reducing 50-point body-part label blitting from ~17.9 ms/frame to ~0.21 ms/frame), and `ImagingPane.set_cursor` preserves 2-argument worker compatibility when `_view_revision == 0`.
- **Cold-cache MP4 header indexing, grouped HDF5 trace import, pose channel visibility, and cache-deletion / `.avv` session restore (`D-270`):** `PyAVReader` (`engine/mp4_index.py`, `engine/pyav_reader.py`) reads PTS and keyframe tables directly from MP4/MOV `moov` header index entries whenever the stream has no B-frames, `ctts`/`cslg` composition offsets, `moof` fragments, or leading `elst` shifts, avoiding multi-gigabyte cold-cache packet scans over external drives (~0.10 s vs ~3.8 min across 34 GB of `mpeg4` video). `ZebrafishBehaviorSource.iter_channel_groups` (`loaders/zebrafish_behavior_chunks.py`) shares one timestamp axis and one sequential HDF5 pass per clock group (`kinematics`, column-chunked 300 Hz `tail`, and 25 Hz `uniform_grid`), while `ImportWorker` (`engine/importer.py`) raises the open-handle ceiling to 128 channels. `ZebrafishPoseSource` marks pose channels `shown=True` and `import_controller.on_import_finished` promotes all-`False` default visibility on routed pose roles so toggling `Show overlay` or `Show Original Tracking` never clears visible fish keypoints. `restore_session` (`ui/source_records.py::explicit_timeseries_loader_for`, `ui/controllers/session_controller.py`), `WindowMutationTarget.add_source` (`ui/mutation_target.py`), and `cache_controller._remove` (`ui/controllers/cache_controller.py`) preserve session-declared `loader_id` classes (`can_open == 0.0`) plus `item_labels`, `coverage_groups`, `declared_epochs`, and `trial_epochs` across `File → Cache → Delete This Trial's Cache`, `Delete All Cache`, `.avv` reload, and Undo of Remove.
- **Multi-plane 2P timeline bounds, 128 MiB HDF5 chunk caching, non-starving fast playback, cached ROI contour blitting, and continuous arrow-key stepping (`D-270`):** `ZebrafishImagingSource` and `HDF5ImagingLoader` open HDF5 containers with a 128 MiB raw-data chunk cache (`rdcc_nbytes`) so multi-frame gzipped 2P chunks do not re-decompress from disk on every frame, `ImagingPane` paints every completed frame of the current view revision instead of discarding in-flight frames when fast playback (`4×`–`10×`) or held arrow keys advance `_last_index`, and `ImagingFrameView` caches the static `All ROIs` polygon overlay as a transparent `QPixmap` layer. `ImagingPane` inserts stacks in chronological master-time order, switches to the Z-plane covering the current master time during scrubbing and playback, and steps `Left`/`Right` across sequential Z-plane boundaries instead of stalling at single-plane edges, while `timebase.apply_timeline_bounds` restores an auto-clamped `0.0 s` playhead when earlier sources finish asynchronous probing after later Z-planes. `Player.jump_relative` scales `Shift+Left`/`Shift+Right` jumps by the active playback rate while playing, re-anchors `MasterClock` immediately so continuous jumps do not stall active playback, and keeps discrete `step_frame` / `jump_relative` seeks synchronous across 3D pose and `Values` readouts alongside `autoRepeat` on Transport step and jump buttons. `WindowShortcutController` registers all printable single-character shortcuts (`J`/`K`/`L`, `I`/`O`, `M`, `[`/`]`, `+`/`-`, `1`–`9`, `?`), reclaims single-key shortcuts from non-editing channel trees, non-editable combo boxes, and read-only text views while honouring open popups and modals, disposes `BatchImportDialog` with immediate focus restoration, and clears lingering `QLineEdit` modified flags on `Return`, filter clear, spinbox commit, `Escape`, or clicks on `ImagingFrameView` and `PlotPane`.

## 0.1.20 — 2026-12-30

### Added
- **Click-placed 3D & 1-camera `BallProp`, `multi_well` & `operant_lever` `ArenaProp` shapes, `Pendulum` derived kinematics, dark beam-break & articulated operant detectors, 1-camera kinematics CSV exports, `Edits` prop/ROI rows, and `.avv` prop/derived session persistence (`D-269`):** `BallPlacementControls` (`core/ball_fit.py`, `ui/ball_placement_controls.py`) adds calibrated multi-camera 3D sphere placement (`2` centre+surface or `>= 4` surface clicks) and single-camera 2D rim-circle placement (`>= 3` rim clicks) alongside 1-camera orthographic FicTrac tracking. `ARENA_SHAPES` (`core/arena_shapes.py`, `ui/arena_param_fields.py`) expands to 14 shapes with `multi_well` and `operant_lever`, exposes all maze, Barnes, zone-object, and pendulum parameters in `ArenaPropControls`, and adds `angle_deg`, `angular_velocity_deg_s`, and `bob_speed` derived kinematic channels for `Pendulum`. `OpticalPropControls` adds `"Dark beam break (occlusion)"` and `"Articulated lever / door"` operant detectors plus Operant ROI and Pose source selectors. `Pick Prop Tracking Features…` and `Export Changes…` add 2D and kinematics CSV targets for 1-camera `ArenaProp`, `BeltProp`, and `BallProp` apparatuses. `Inspector → Edits` (`ui/changes_panel_props.py`) lists and undoably deletes saved Physical Props, Arena ROIs, and Physical Calibrations/Mappings, `ROIDialog` adds undoable `PolygonROI` vertex insertion/deletion with screen-scaled drag handles, and `.avv` `SessionState` (`ui/session_prop_restore.py`) persists and restores plotted `prop_derived:*` / `physical_pose:*` traces (including pins), live 3D/2D `Physical Animal Form`, synthetic operant TTL triggers, and self-contained relinkable prop snapshots.
- **Calibrated 4-angle 3D-to-2D demo with synced horizontal ladder, quadrupedal mouse gait, and 11-region `Welcome to Demo Mode` guide (`D-268`):** `avialsync demo` (`demo_scene.py`, `demo.py`) generates a 3D mouse walking in a diagonal quadrupedal gait (9 tracked forelimb-and-head keypoints plus untracked rung-planted hindlimbs and balancing tail) across a solved 11-rung `Horizontal Ladder` prop (`pose-3d/Horizontal Ladder_prop.toml`) and projects it through four calibrated pinhole cameras (`pose-3d/calibration.toml`: front-left 3/4 CFR, side-oblique CFR with `+1.234 s` offset, overhead-right CFR with `3600 ms/h` clock drift, and rear-right 3/4 VFR) into `640×360` `.mp4` videos and four frame-matched editable 2D tracking tables (`pose_camera_*.csv`), enabling `Fix Tracker` and `Show Original Tracking` out of the box alongside 6 plotted sensor and ephys channels. `DemoSplashDialog` (`ui/demo_splash.py`, `ui/demo_splash_layout.py`) adds `Status Bar` and `Cache & Tasks` callouts for 11 non-overlapping workspace regions under a plain `Welcome to Demo Mode` heading.

### Changed
- **Uncluttered 3D/prop label defaults, visual-media workspace dominance, and 4-camera `2 × 2` auto-grid (`D-268`):** `3D body-part names` (`tracking.3d_point_labels`) now defaults to off (matching 2D `Body-part names`), and generic auto-numbered `"Rung N"` / `"Step N"` captions are omitted on 2D and 3D ladder overlays while custom step names and irregularity tags remain visible. `WorkspaceLayout` (`splitter/proportions_v3`) rejects saved plot-heavy vertical splits (`< 55 %` media share) so `Video + 3D` or `Imaging` keeps the dominant `68:32` height, expands `ImagingPane` across 100 % of the top visual width when no videos are loaded, and auto-enables `2 × 2` `Grid View` when four or more cameras open in `MainWindow` (preserving manual `View → Grid View` toggles).

### Fixed
- **Physical props geometry, Rule-8 optical staging, cross-frame animal–prop interactions, VFR `*_physical_3d.csv` re-import, 3D prop bounds, and non-destructive `Props` editing (`D-269`):** FicTrac optical ball exports `quat_w, quat_qx, quat_qy, quat_qz, omega_deg_s, quality` (preventing 3D-pose hijacking by `AOLEksLoader`), optical wheel/belt/ball runs stage CSVs outside recording folders until explicit `PropProposalReviewDialog` acceptance (`Rule 8`) and rebind existing wheels and continuous belt travel channels on apply, and `bound_task_to_preview_window` resolves VFR frames via `frame_index_at` (`Rule 6`). Visual-only belts auto-unwrap modular loop travel when `lap` is unset and interpolate intermediate 3D/2D `surface_mark` coordinates (alongside SLERPed intermediate visual ball landmarks), `rollers_from_corners` normalizes CW/CCW 4-corner ordering, and 1-camera belts/arenas never leak projections onto other cameras. `Rotarod` and `Pendulum` anchor elapsed time to `start_time_s` or `master_times[0]` so UTC `1.7e9` timestamps never overflow RPM or alias radians, `Pendulum` scales gravity by `units` (`mm`/`cm`/`m`), `y_maze` and `t_maze` use hub-first physical clicks, `plus_maze` emits named open/closed arm zones and 3D closed-arm walls, `ArenaZone.holes` eliminates keyhole-bridge edge-distance and centroid distortion on `border`/`rim` zones, and `barnes` prioritizes `target_hole` in `active_zone_id`. `compute_prop_animal_interactions` supports 2D poses across all prop families, applies unmaterialized `Fix Tracker` / `Fix Identities` edits, scales `Wheel` distances by `1 / wheel.world_per_unit`, evaluates dynamic props at `times[i]`, and excludes `missing`/`raised`/`lowered` ladder steps from slip-plane SVD fits. `evaluate_physical_mapped_pose` transforms 3D prop loci into the active `ArenaProp` or `ROICalibration` coordinate frame, `available_calibration_choices` scopes 2D ROI calibrations to their owning camera without unselected arena contamination, and `AOLEksLoader` preserves exact VFR `time_s` and morphometry/zone columns on `*_physical_3d.csv` re-imports. `Props` preserves custom TOML keys on `Arena` save, blocks 0-anchor ghost arenas, renames edited `Name` fields in place instead of cloning, allows spaces in `_WheelSetupDialog`, seeds single-point `Previous`/`Next` re-clicking, pops draft clicks on `Ctrl+Z` before `SessionDocument` history, exits `Pan Videos` on `Escape` before cancelling drafts, culls 2D back-hemisphere ball marks, includes visible 3D props/wheels in `Tracking3DPane` scene bounds with dashed extrapolated/zone rendering, syncs `WellGridROI` controls on selection in `ROIDialog`, and preserves existing per-camera `pose-3d/` folders when cameras span directories.
- **Values tab channel-toggle latency and cross-platform demo file publication (`D-268`):** `ReadoutPanel` (`ui/readout_panel.py`) pools single-source flat channel readout rows in place across channel hide/show toggles and defers source rebuilds while the `Values` tab is hidden, eliminating UI-thread reparenting spikes during rapid channel visibility changes. Demo video, CSV, and prop generation stages UTF-8 partial writes and publishes through `artifact_io.replace_atomic` with post-close timer/job shutdown guards.

## 0.1.19 — 2026-12-28

### Added
- **Reversible live timeline alignment preview, header-skip and full-IANA CSV import, and all-column active-low/`ns` DAQ trigger configuration (`D-267`):** `SyncWizard` (`ui/sync_live_preview.py`) adds a checkable `Preview on timeline` toggle (also used by `Check alignment`) that previews unaccepted alignment fits on live video panes and plots and restores the prior `TimeMap` on cancel or parameter edits. `ImportWizard` and `CSVLoader` add header `skip_rows` and a searchable full-IANA timezone picker. `TriggerCSVSource` and `TriggerEvidenceDialog` inspect non-hinted numeric DAQ columns (`din0`, `ch0`, `ai0`), support `ns` timestamps and `active_low` falling-edge pulse previews, and disambiguate duplicate camera filenames by parent directory.
- **Session-persisted mutually-exclusive ethograms, inline `Edits` marker/bout editor, ROI/physical-pose controls, prop rename and `Preview (5 s)`, `>= 2`-view 3D markers, and `Fix Identities` navigation (`D-267`):** `EthogramBar` and `EthogramConfigDialog` (`ui/ethogram_dialog.py`) persist `1`–`9` point/bout labels and mutual-exclusion groups in `.avv` sessions via `SetEthogramSlotsCommand`. `Edits` (`ui/changes_panel_helpers.py`) edits marker labels, reviewer comments, `t_start`/`t_end` spans, and 3D marker names inline, batch-deletes selected edits via `BatchCommand`, and exports 8-column bout CSVs (`t_end`, `duration_s`). `ROICalibrationDialog` adds editable `Src Z` world coordinates and per-anchor `Residual` pixel columns, and `ROIDialog` adds `Update Selected ROI` and `Adjust Handles`. `PhysicalPoseDialog` routes configurations through `SetPhysicalPoseMappingCommand`, auto-refreshes derived traces on pose edits, and adds `Remove Plotted Traces`. `Add 3D Marker` triangulates immediately from `>= 2` calibrated camera views. `PropsPanel` adds `New` and `Rename…` (`PropRenameDialog`), `OpticalPropControls` adds detector thresholds and `Preview (5 s)`, `IdentityPanel` adds a pose-source selector and `Alt+Up`/`Alt+Down` crossing navigation, and `Values` reports per-camera frame counts across `A–B` intervals.
- **Pose `NaN`/interpolation proofreading, 2P `Mean`/`Max`/`Std` projections and scale bar, 3D view snaps, plot Y-range/gain controls, and transport time-jump / `0.25×`–`8×` shuttle stepping (`D-267`):** `Fix Tracker` (`ui/point_edit_actions.py`) adds context-menu actions to place missing keypoints, mark occluded points `NaN`, revert edited points, linearly interpolate `NaN` spans (`BatchCommand`), and filter `Visible body parts`, alongside camera tile drag-reordering and workspace-persisted camera zoom/pan. `ImagingPane` (`ui/imaging_projection.py`) computes off-thread `Mean`, `Max`, and `Std` temporal projections, probes `float32` `Full range` bounds, toggles `All ROIs` contours, displays numeric level windows, and draws a `µm` scale bar. `Tracking3DPane` adds `Top`, `Side`, and `Front` camera snaps. `PlotPane` adds `SetPlotViewStateCommand`, `Alt+Wheel` Y-gain scaling, `Set Y Range…`, `HeatmapScaleBadge`, `Center` playhead, and draggable `Measure A`/`Measure B` pins. `TimelineOverview` adds `Ctrl+Wheel` zoom and constant-phase zoomed viewport dragging, and `Transport` adds `0.25×`–`8×` `J`/`K`/`L` shuttle stepping with a reverse-direction indicator plus typed `UTC`/`Local` time jumps.

### Changed
- Expanded `core/annotation_io.py::MARKER_COLUMNS` to 8 columns (`label`, `comment`, `t_master`, `video_path`, `frame_index`, `media_timestamp`, `t_end`, `duration_s`) and extended `.avv` `SessionState` (schema v15, backward-compatible defaults on older files) with `physical_pose_mappings`, `ethogram_slots`, `grid_view`, `plot_row_height`, `bone_mode`, `bone_thickness`, and `MarkerEntry.comment` (`D-267`).
- Separated `File → Save Session` (`Ctrl+S`, saving in place when a session path is open) from `File → Save Session As…` (`Ctrl+Shift+S`), added `File → Open Folder…` (`Ctrl+Shift+O`) and a single-column `250 px` welcome screen (`Open Videos…`, `Open Sensor/Ephys Data…`, `Open Folder…`, `Try the demo session`, and conditional `Recover Unsaved Work…`), and added search filtering and multi-shortcut default restoration to `Help → Keyboard Shortcuts` (`D-267`).

### Fixed
- **Proxy binding, error recovery actions, background job cancellation, sync evidence discovery, macOS CLI `QFileOpenEvent` filtering, Windows atomic replacement retries, and multi-mode plot interactions (`D-267`):** `Open Proxy` rebinds the existing camera pane in place without duplicating panes or resetting its `TimeMap`. `WindowFeedback.report_failure` wires `PresentedError.recoveries` (`Locate file…`, `Choose settings…`, `Copy diagnostics`, `Open log`) onto `NotificationStrip`, scopes status-bar cancel to the active job, and adds per-row `Cancel` buttons in `JobsPanel`. `collect_sync_evidence` includes unplotted pending channels, and `nudge_sole_sensor` steps a sole loaded sensor by one sample interval. `ImportWizard` blocks `OK` when the selected time column fails to parse or an anchor date is invalid. macOS startup `QFileOpenEvent` filtering ignores non-existent CLI subcommand tokens (preventing `avialsync demo` from opening a spurious import dialog for `demo`) and deduplicates CLI path echoes. `artifact_io.replace_atomic` retries transient Windows `PermissionError` locks during stimulus-grid MP4 publication and recovery snapshot replacement. Window teardown stops periodic autosave, deferred resize, and highlight timers so post-shutdown recovery jobs cannot reactivate the stall watchdog. `PlotModeCanvas` forwards context menus, measure pins, `A–B` shading, and `Ctrl+Wheel` zoom in `Grouped`, `Overlaid`, and `Heatmap` modes, and `Transport` clears individual `I`/`O` loop pins on re-click and normalizes `In > Out` pins.

## 0.1.18 — 2026-12-27

### Added
- **Click-based ROI physical calibration, physical animal body-form morphometry, 3D/2D form visualization, and `*_physical_3d.csv` export (`D-266`):** non-modal `Edit → Calibrate Physical Space from ROI…` (`ui/roi_calibration_dialog.py`, `core/roi_calibration.py`) calibrates physical `(X, Y, Z)` coordinates (`mm`, `cm`, `m`) without a checkerboard from a 2-point ruler scale, a 4+ point planar floor/ROI homography (seeded from saved ROIs, well plates, or `ArenaProp`s, with optional per-bodypart height `z` parallax offsets), a 6+ point 3D box camera fit (combinable across two or more cameras into a multi-camera `Calibration`), or a 3D pose-to-arena Umeyama alignment. Fitting previews physical axes and grids with `RMS px` and `RMS units` before explicit `Apply Physical Calibration` (`Rule 8`, undoable `SetROICalibrationCommand`, saved in `<video>_avialroi.toml` and `.avv` sessions). `Edit → Map Tracking to Physical Space…` (`ui/physical_pose_dialog.py`, `core/physical_animal_form.py`) maps 2D or 3D tracking (incorporating all `Fix Tracker` and `Fix Identities` edits) into metric coordinates, perspective-corrected speeds, articulated body-form morphometry (`body_length`, `elongation_ratio`, `spine_bend_deg`, `body_width`, `body_form_area`, `stance_width_*`), and arena zone, wall, and prop metrics, plots live pyramid traces via `DerivedPhysicalPoseWorker`, renders the metric animal skeleton, body-ellipse envelope, and arena heading in `Tracking3DPane` and 2D cameras under registered overlay `tracking.physical_form`, and exports `<source>_physical_3d.csv` (with `_avialsync.json` provenance) via `File → Export Changes…` for `AOLEksLoader` re-import.
- **Plugin API v2 `VideoAnalyzerPlugin`, sequential native-depth frame streaming, `_avialroi.toml` arena/multi-well/exclusion ROIs, and dynamic plugin overlays (`D-263`):** `PyAVReader.iter_frames` and `extract_native_greyscale` stream 8–16-bit video sequentially without evicting the interactive scrub cache; `Edit → Arena ROIs & Masks…` (`ui/roi_dialog.py`, `core/rois.py`) places undoable `RectROI`, `CircleROI`, `PolygonROI`, and `WellGridROI` (`PlaneView` multi-well plates) and cross-hatched exclusion masks saved in `<video>_avialroi.toml` and `.avv` sessions under registered overlay `tracking.rois`; `Edit → Run Video Tracker / Analyzer…` (`ui/analyzer_dialog.py`, `engine/analyzer_worker.py`) runs discovered `VideoAnalyzerPlugin` analyzers via `MainWindow._run_job`, registers CVD-safe `PluginFrameOverlay` layers in `View → Overlays`, imports generated 2D, 3D, and time-series CSVs directly into `Fix Tracker` and `Fix Identities…`, and presents `PropMotionProposal` evidence for explicit user review (`Rule 8`).
- **`ArenaProp` behavioral apparatus geometries, encoder-free optical prop kinematics, visual operant synthetic TTLs, and animal-to-prop interaction traces (`D-264`):** fifth physical-prop kind `Arena / Apparatus` (`core/arena_props.py`, `pose-3d/<name>_prop.toml` v3) supporting 12 calibrated-3D or 1-camera `PlaneView` metric shapes (`open_field_box`, `circular_arena`, `y_maze`, `t_maze`, `plus_maze`, `radial_arm`, `barnes`, `water_maze`, `beam`, `rotarod`, `zone_object`, `pendulum`) with derived behavioral zones and solid/dashed 2D and 3D wireframes; background `Optical & Interaction Tools` in Props (`core/optical_prop_kinematics.py`, `core/visual_operant_detectors.py`, `core/prop_animal_interactions.py`, `engine/optical_prop_worker.py`) for FicTrac-style speckled-ball 3-DOF rotation, rectified belt phase-correlation and kymograph speed and lap proposals, spatial-Fourier wheel spoke tracking, operant LED/beam/lever/lickspout synthetic TTL extraction, and bodypart-to-prop distance, bearing, head-gaze, zone-occupancy, and ladder/beam foot-slip channels.
- **Built-in zero-AI `Classical Particle & Arena Tracker` and wired-animal de-cabling engine (`D-265`):** pure-NumPy/SciPy `ClassicalParticleTrackerPlugin` (`src/avialsync/analyzers/particle_tracker/`, packaged in `pip install avialsync` wheels and standalone `.exe`/`.dmg`/`.AppImage` installers via `_BUILTIN_ANALYZERS` and `avialsync.analyzers` entry points, alongside the third-party package template `examples/plugins/avialsync-plugin-particle-tracker/`) providing percentile/EMA/Beer–Lambert backgrounds, 16-bit texture-variance albino rodent detection, glint rejection, Viterbi head–tail disambiguation, arc-stepping zebrafish tail skeletons, Joseph-form Kalman RTS smoothing, 3-mode Freezing/Cruising/Bout IMM, SMC particle filtering, Hungarian + GMM multi-animal linking, calibrated multi-camera 3D triangulation, 4-stage ephys/miniscope cable erasure and dual-LED headstage tracking, and presets for walking/tethered-WBA flies, 96-well larval zebrafish, and wireless/tethered rodents.

### Changed
- Extended `LoaderRegistry` (`_BUILTIN_ANALYZERS`, `avialsync.analyzers` entry points, and `~/.avialsync/plugins/` drop-ins), `File → Plugins`, and `avialsync plugin-check` to discover, validate, and toggle built-in and third-party `VideoAnalyzerPlugin` analyzers alongside loaders and session scanners (`D-263`, `D-265`).
- Generalized `PropStore`, `pose-3d/<name>_prop.toml` (`PROP_VERSION = 3`), `Edit → Pick Prop Tracking Features…`, and `.avv` `SessionState` (`rois` and `roi_calibrations`) to persist `ArenaProp` behavioral apparatus records, `<video>_avialroi.toml` ROIs and `[calibration]` tables, and `BallBinding.invert_quaternion` across sessions (`D-262`, `D-263`, `D-264`, `D-266`).
- Surfaced direct **Pick Prop Tracking Features…**, **Calibrate Physical Space…**, and **Map Tracking to Physical Space…** shortcuts inside the **Props** inspector, unified mutual exclusion across video click modes (`Pan Videos`, `Add 3D Marker`, `Fix Tracker`, Props placement/checks, and ROI calibration) with `Escape` cancellation, step click undo, and calibrated epipolar guide curves, and synchronized 3D prop and wheel visibility with `View → Overlays` (`D-262`, `D-266`).

### Fixed
- **Physical props geometry, kinematics, persistence, and CSV round-trip (`D-262`):** lens-aware undistorted homographies in `PlaneView` for 1-camera ladders and side-view belts when calibrated; 2×2 Gram oblique 3D ladder spacing, collinear belt-corner and midplane roller-ambiguity guards, bounded cheiral wheel fitting with `WheelSpec`/`WheelGeometry` validation and `dropped_third` retention, smooth analytic-Jacobian `soft_l1` rotary calibration with narrow-sector monotonicity checks, `BallBinding.invert_quaternion` support for passive world-to-body IMUs and conditioned 3-axis ball motion calibration; sparse visual keyframe linear/SLERP interpolation, 2nd-order Lagrange VFR gradients, `atan2` angular speed, hemisphere continuity across `NaN` gaps, physical-unit wheel `rim_speed`, 1-camera 2D ladder CSV projection, back-hemisphere ball `likelihood = 0.0` masking, radial-distortion fold-over guards, and live-vs-export sensor gap/`NaN`/timestamp parity; case-folded tombstone enforcement against ancestor prop resurrection, command-bus undo/redo for `PropTrackingSelectionStore`, exact `"cm"`/`"m"`/unitless `""` round-trip in `*_prop_3d.csv` (`is_prop_tracking_3d_csv` excluding re-imports from `pose_3d_clock`) and trimmed `template_2d` frames in `*_prop_2d.csv`; plus automatic `pose-3d/calibration.toml` acquisition on video-only sessions and live `TimeMap` motion-check re-sampling.

## 0.1.17 — 2026-12-07

### Changed
- Reduced the `camera.loupe` corner precision magnifier inset from `5×` to `3×` magnification (60 % of the prior zoom factor) during `Fix Tracker` drags and 3D marker placement so surrounding anatomical and apparatus landmarks stay visible inside the inset (`D-260`).
- Clarified across `README.md`, `Installation`, `Troubleshooting`, and developer release docs that desktop installers ship permanently as direct unsigned open-source builds (outside the Apple App Store and Microsoft Store) with step-by-step one-time first-launch OS approval instructions, and hardened `packaging/macos/sign_notarize.sh adhoc` to re-sign extensionless Mach-O binaries and assert zero residual vendor `TeamIdentifier` values inside `AvialSync.app` (`D-261`).

### Fixed
- **Session document, timing, and sidecar validation (`core/`):** `SessionDocument` now emits dirty-state transitions when cleared and stays dirty when a clean save checkpoint is evicted or undone across (`D-087`, `D-088`); `PyramidBuilder` preserves gap spans and sub-sample gaps across decimation boundaries; `MasterClock` clamps reversed/out-of-bounds A/B loop markers when bounds shrink; `TimeWarp` validates monotonic gap intervals; exact-sync `.npz`, pose, point-edit, identity-swap, prop TOML, and calibration readers reject malformed records cleanly instead of crashing on corrupted inputs (`D-160`, `D-201`).
- **Playback, video decoding, and background job cancellation (`engine/`):** import, proxy, drop-scan, stimulus-grid, annotation-frame, and changes-export workers honour cooperative cancellation without emitting false completion notifications or leaving orphaned output files (`D-091`, `D-107`); `Player` wraps A/B loops cleanly in forward and reverse playback and steps across VFR/gapped cameras without getting stuck on sub-millisecond deltas (`D-075`, `D-250`); `SegmentedReader` releases open segment containers at LRU eviction and close; high-bit-depth display LUTs clamp invalid level windows safely (`D-093`).
- **Built-in loaders and readonly-parent recording folders (`loaders/`):** AOL microscope/camera discovery never walks above filesystem permission boundaries (fixing `PermissionError` when recordings sit under restricted parent directories) (`D-205`, `D-208`); CSV, tracking, Neo, AOL encoder/EKS/metric, Vicon C3D, NWB, video, and HDF5/TIFF imaging loaders close file handles deterministically on error and handle single-sample, non-monotonic, negative-origin, and missing-stream inputs without unhandled exceptions (`D-070`, `D-188`, `D-190`).
- **Detached windows, session reset, undo, plots, and overlays (`ui/`):** detached camera windows and pop-out inspector pages stay synchronized on source removal, session reset, and shutdown (`D-249`); `Reset Session` clears 3D pose state, stimulus blinkers, calibration jobs, and active modes completely; `Use All overlays` on a camera pane is undoable via the command bus (`D-087`, `D-090`); `Align Camera Frame Timings…` probes sidecars off the UI thread and restores prior base offsets on undo (`D-258`); 2D `Heatmap` plots render recording gaps transparently instead of smearing adjacent samples (`D-252`); `Stimulus blinker` eliminates idle timer polling when no blinkers are active (`D-257`).
- **Packaging, CI, documentation, and developer tooling:** GitHub Actions workflows run all JavaScript actions on Node 24 majors (`upload-artifact@v7`, `download-artifact@v8`, `action-gh-release@v3`), evaluate Windows/macOS signing and notarization secret-presence flags at job `env` scope so configured credentials are never skipped by step-level `if:` ordering, verify all four version authorities on tag push, and sign the Windows executable before building the Inno Setup installer; macOS release signing applies hardened-runtime entitlements (`allow-unsigned-executable-memory`, `disable-library-validation`) inside-out across bundled dylibs, `.so` extensions, frameworks, and executables (`D-075`); conda recipe dependencies use canonical `conda-forge` names (`python-xxhash`, `python-neo`); `avialsync` ships a PEP 561 `py.typed` marker; user and technical guides refresh all stale screenshots and illustrate `0.1.14`–`0.1.16` workflows.

## 0.1.16 — 2026-12-03

### Added
- Non-modal **Demo Mode** workspace guide popup (`ui/demo_splash.py`, `ui/demo_splash_canvas.py`,
  `ui/demo_splash_layout.py`) shown exclusively when opening the built-in demo (`avialsync demo` or
  `Try the demo session` on the welcome drop screen): captures the live populated workspace once demo
  cameras, 3D pose, and plots render, frames it with numbered CVD-safe region boxes and leader arrows
  (`Side Menu (Inspector)`, `Video Panes`, `3D Pose View`, `Marks & Video Tools`, `Plotting Area`,
  `Channel Scales`, `Time Span & Modes`, `Data Streams & Marks`, and `Timeline Scrubber`) with
  interactive hover/arrow-key spotlighting across `System`/`Dark`/`Light` themes, displays a `DEMO MODE`
  status badge, and provides a one-click `Click here for Documentation (Read the Docs)` button alongside
  `Explore Demo` (D-259).
- `Align → Align Camera Frame Timings…` dialog (`ui/camera_timing_dialog.py`) and automatic camera
  frame-timing sidecar detection (`loaders/camera_timing.py`) when opening or dropping camera videos:
  detects associated `*-relative times.txt` and frame-number/timestamp `.txt`/`.csv` files (ignoring
  pose/DLC CSVs), aligns frame numbers and hardware exposure drops onto the master timeline, shows the
  active timing file (`Frame timing file · <name>`) on camera cards and in `Properties`, persists choices
  across `.avv` sessions, and supports switching timing files or reverting to video container timestamps
  with full `Undo` / `Redo` (D-258).
- Checkable `Pan Videos` tool button (`View → Pan Videos`) in the lower video toolbar plus `Ctrl`+left-drag
  panning on magnified camera views (alongside middle-mouse drag, including while `Fix Tracker` or `Add 3D
  Marker` is active) (D-258).
- Registered `Stimulus blinker` video overlay (`camera.stimulus_blinker`) drawing a publication-style
  blinking circle in the exact plotted trace colour of selected stimulus/TTL channels at the top-left of
  each camera view below the file name while the signal is high (selectable from plot right-click `Show
  Stimulus Blinker on Video` or `View → Overlays → Stimulus Blinker Channels`, undoable, persisted in
  `.avv` sessions, with threshold and active-low preferences in `Edit → Preferences → Overlays`), rendered
  identically across live playback, `Export Snapshot` (`Ctrl+E`), `Export Stimulus Grid…`, and `Export
  Annotation Grid…` (D-257).
- `File → Export Annotation Grid…` (also in `Edits` and `Exports`), offering annotation-aligned `.mp4`
  comparison grids, per-annotation video clips, and `Aligned frame images (.png)` exports across all or
  per-label annotations and flags (D-257).

### Changed
- Unified per-source drift labels and tooltips from `Drift:` / `clock gains` to `Clock drift:` across
  video, sensor, and imaging cards, `Timing` disclosures, spinboxes, and the alignment wizard (D-258).
- Moved `Grid View` out of the sidebar `Videos` header into the leftmost slot of the lower video toolbar
  (ahead of `Flag Frame` and `Pan Videos`), driven by `View → Grid View` (D-258).
- Renamed the `Messages` inspector page to `Log` and `Changes` to `Edits` across the inspector rail,
  headers, `Data Streams`, `View → Inspector`, `Preferences`, and event-source pickers while keeping the
  main menu bar's `Edit` distinct (D-257).
- Expanded descriptive tooltips across menus, inspector rail tabs, transport controls, plot headers, zoom
  strips, and video toolbars, including a `Flag Frame` tooltip pointing to segment labelling and `1`–`9`
  behaviour keys in `Edits` (D-257).

### Fixed
- AOL joined-trial cameras (`AOLJoinedCameraSource`) and default `.txt`/`.csv` camera frame-timing
  sidecars now align consistently across all cameras: a first camera starting on a later trial or
  carrying a non-zero container `start_time` no longer shifts `session_start_time` relative to other
  cameras, sibling AOL `*-relative times.txt` files share one median trigger epoch, 0-based CSV
  frame counters advance monotonically across joined trials while keeping inter-trial gaps at high
  frame rates, `.avv` sessions persist joined `segments` instead of disposable cache CSVs, and video
  cards, tile labels, `Properties`, and `Align Camera Frame Timings…` display the camera name and
  joined timing files instead of `joined_trials` (D-258).
- Setting or dragging `A–B` measure pins across dense 128+ channel stacks now reuses `PlotItem`
  measure lines, skips culled off-screen rows, and pools readout delta/statistics widgets to stay
  within the 500 ms UI responsiveness budget on all platforms (D-257).
- Hiding or clearing all plotted channels and re-enabling them now restores full-width plot geometry
  immediately instead of leaving rows compressed in a corner (D-257).
- Menu, checkbox, tree, and table checkmarks now share one crisp accent-coloured tick (`system_accent`,
  matching the seek bar) across `System`, `Dark`, and `Light` themes instead of rendering low-contrast
  black-on-dark or white-on-light marks (D-257).
- Plot `Set Measure A` / `Set Measure B` now spans every visible channel and mode band, stays
  bidirectionally synchronized with the transport `A–B` markers (including `Clear Loop`), and normalizes
  `t-` to `t+` in linear past-to-future order regardless of click order across measure pins, `A–B`
  ranges, and `1`–`9` behaviour bouts (D-257).

## 0.1.15 — 2026-12-01

### Added
- Frame-matched 3D (`<Prop>_prop_3d.csv`) and per-camera 2D (`<Camera>_<Prop>_prop_2d.csv`) physical-prop
  tracking CSV exports for wheels, ladders (clicked steps + generated rungs), belts, and balls in
  `File → Export Changes…` and the `Exports` tab, `Edit → Pick Prop Tracking Features…` (plus inline
  `Export Changes` access) for undoable feature/output subset selection, optional derived kinematic
  channels (`turn_deg`, `angular_velocity_deg_s`, `rim_speed`, `travel`, `speed`, `quat_w/qx/qy/qz`,
  `angular_speed_deg_s`) with one-click live timeline plotting, and direct 1-to-1 frame-matched CSV
  re-import through `3D Tracking (EKS)` and `Tracking Data (2D/3D)` (D-256).
- Registered `3D reprojection skeleton` overlay (`tracking.reprojection_skeleton`) with live 3D
  skeleton connectivity, independent raw/reprojected marker and skeleton layer toggles, solo-white vs
  dual pastel sky-blue skeleton comparison rendering (keeping body-part marker colours synced with the
  3D view), `Edit → Pick Reprojection Markers…` (plus inline `Export Changes` access) for undoable
  per-camera marker subset selection shared across live overlays and exports, and drop-in per-camera
  `*_reprojected.csv` export in `File → Export Changes…` and the `Exports` tab preserving headers,
  `scorer`, unselected 2D columns, and `likelihood` untouched (D-255).

### Fixed
- Video overlay track/skeleton legends now anchor below the top-left camera header with solid/dashed
  limb swatches, right-edge elision on narrow tiles, and full chrome avoidance (`chrome_rects`), keeping
  the bottom-right zoom/pan coordinate readout (`x`, `y`) unobstructed and preventing prop/wheel/loupe
  collisions (D-255).
- `Export Changes`, `Relink`, and `Batch Import` tables disable multi-line cell word-wrapping and
  middle-elide long paths so Windows drive colons (`C:\…`) no longer break onto a clipped second line
  as `C:...`, while `Export Changes` hides unused retraining `Format` / `Scorer` columns and keeps
  per-row default destinations beside each recording (D-255).
- Per-camera `*_reprojected.csv` exports now re-open directly via `File → Open` and single-file drag
  and drop while remaining skipped on folder drops, match live overlay frame alignment for custom 3D
  markers and loose XYZ channel triplets, and validate destination rows cleanly in `Export Changes`
  (D-255).
- Physical-prop tracking exports and derived channels now read unplotted sensor motion channels directly
  from disk caches, store live derived prop arrays inside the managed `sources/` cache with Windows
  mmap-safe re-plotting, record undoable visibility commands when hiding plotted derived rows, refresh
  plotted derived traces automatically when a prop or its bound sensor/camera alignment changes,
  evaluate visual-only prop observations against the calibrated reference camera's exact `TimeMap`
  coverage bounds, and round-trip blank-`time_s` or non-`mm` `*_prop_3d.csv` files cleanly (D-256).
- Reopening a saved `.avv` session or recovering unsaved work now restores `reprojection_markers`
  (remapping relinked camera paths) and `prop_tracking` feature selections instead of resetting them
  to defaults, and `Export Snapshot` (`Ctrl+E`) now renders sticky pinned plot rows as well as active
  `Grouped`, `Overlaid`, and `Heatmap` plot modes (D-252, D-255, D-256).
- Desktop installers now survive consoleless (`sys.stdout`/`sys.stderr = None`) launches and write
  unexpected startup tracebacks to `<cache_root>/logs/startup.log` (with a diagnostic dialog on
  desktop builds), accept macOS Finder `-psn_*` launch flags, Finder file-open events, and bare
  `"Open With"` `.avv`/folder arguments, ad-hoc re-sign nested frameworks and stage `AvialSync.app`
  with `ditto` on unsigned macOS builds, clean prior `_internal` DLL trees on Windows Inno Setup
  upgrades with `upx=False`, and isolate Linux `AppImage` launches from host `PYTHONHOME` /
  `PYTHONPATH` / `QT_PLUGIN_PATH` variables.
- `avialsync --version` (`-V`) prints the running package version cleanly on the CLI without starting Qt,
  and frozen PyInstaller bundles now ship the root AGPL-3.0-or-later `LICENSE` file alongside
  `CITATION.cff` (D-076, D-228).
- `Edit → Fix Tracker` disables with an explanatory tooltip until a camera and 2D tracking data are
  loaded, off-thread `Suspect Frame` scans pin reader caches and report read errors cleanly, and
  `Export Data Slice` honours `.parquet` destinations instead of falling back to CSV (D-107, D-200,
  D-251).

## 0.1.14 — 2026-11-25

### Added
- Multi-monitor detachment for the 3D view, the two-photon imaging pane, individual camera tiles, and
  secondary inspector pages (`Values`, `Changes`, etc.), undoable camera reordering (`Alt`+drag or
  pane menu), persisted per-camera and 3D view transforms, collapsible `Open Files`, and optional
  toolbar text labels (D-249).
- Bidirectional `J`/`K`/`L` shuttle playback, draggable point and range annotations on plots and Data
  Streams, `Edit → Mark A–B Range` (`Shift+M`), `Previous / Next Marker` (`Alt+←` / `Alt+→`),
  configurable `1`–`9` point/bout ethogram hotkeys, and `Changes` kind/text filtering (D-250).
- Registered 2D pose skeleton limbs, fading motion trails, low-confidence point cues, a 5× corner
  magnifier loupe, calibrated multi-camera epipolar guide curves, and off-thread `Previous / Next
  Suspect Frame` (`Ctrl+[` / `Ctrl+]`) navigation (D-251).
- Cursor-anchored `Ctrl`+wheel plot zoom, middle-drag / `Shift`+left-drag horizontal pan,
  synchronized hover crosshairs with inline value pills and on-canvas `Δt`/`Δy` measure callouts,
  sticky pinned plot rows, `Stacked` / `Grouped` / `Overlaid` / `Heatmap` plot modes, unified signal
  grouping across `Sources`, plot gutters, and `Plots`, and a grouped visible-only `Values` inspector
  with collapsible summary statistics for dense ROI/electrode banks and a clean empty-state layout
  (D-252, D-254).
- Perceptual imaging colormaps (`Viridis`, `Magma`, `Inferno`, `Turbo`), under/over-exposure clipping
  highlights, live `(x, y)` pixel intensity readouts, and bidirectional 2P ROI-to-plot linking
  (D-253).
- Alignment setup starts from the recording, with narrow Settings and Results pages, one
  Preview/Apply footer, a concise result card, and grouped checks and export (D-241, D-242).
- Alignment results are judged over the overlap of the recordings and say why a match was
  rejected (D-243).

### Changed
- Imports state the timebase they read and show the parsed times; epochs are read at the right
  scale (D-244).
- File → Cache no longer deletes anything in one click, and proxies are written where you choose
  (D-244).
- Keyboard lanes, honest labels, bulk relink, and readable Preferences (D-244).
- A saved prop's TOML carries its own projection and recording references, so its geometry
  reloads without the session that made it (D-245).
- Internal: the main window is composed of focused modules; behaviour is unchanged (D-248).

### Fixed
- Multi-camera clip exports (`Export Trimmed Video Clip…` and per-event stimulus clips), scrubbing
  proxies, stimulus-grid exports, and retraining exports now disambiguate joined-trial
  (`FaceCam.avi/joined_trials`) and multi-folder (`left/video.mp4`, `right/video.mp4`) camera stems,
  resolve real container extensions instead of `.json` for segmented manifests, avoid silently
  overwriting existing files in folder-based exports, and enforce `artifact_io` source/cache guards on
  proxy, clip, and stimulus-grid writers; standalone PyInstaller bundles also include `avialsync` /
  `zarr` / `numcodecs` dist-info metadata, `aiohttp` / `fsspec` HTTP streaming, `neo.rawio`, and
  `tzdata` timezone data (D-197, D-216, D-244).
- Joined multi-trial camera manifests (`*.segments.json`), directory-backed `.nwb.zarr` stores, and
  enclosed or streamed NWB `ImageSeries` now report true underlying media byte sizes rather than
  manifest/inode metadata sizes, exclude unrecorded inter-trial `GAP_FACTOR` breaks from VFR and
  instantaneous frame-rate readouts so steady joined cameras are no longer flagged as `0.01 fps` VFR,
  split both the `Transport` seek bar and `PlotHeader` (`Time span` vs plot mode/fit/reset buttons)
  cleanly across two non-overlapping rows when open side panels narrow the central workspace column,
  preserve a usable `Time span` slider width inside `PlotControlStrip`, keep `ChangesPanel` `Detail`
  labels and `PropsPanel` spinboxes legible at default dock width, and elide narrow `ImagingPane`
  status readouts cleanly (D-009, D-170, D-216, D-217).
- Frame-by-frame stepping (`←` / `→`, `,` / `.`, and transport `Prev frame` / `Next frame`) and
  timeline scrubbing stay synchronized across multi-camera rigs, 2D overlays, 3D pose, two-photon
  imaging, plots, and `Values`: backward steps from mid-interval positions always advance to the
  previous frame rather than re-selecting the current frame; co-exposed cameras within 1 ms advance
  and step back together in one key press without leaving sibling cameras one frame behind; paused
  video OSD and 2D overlays flush without playback throttling; `Tracking3DPane` uses causal
  `pts <= t` sample selection with live `TimeMap` references; `PyramidReader.sample_at` and
  `MappedChannelReader.available_sample_at` absorb sub-microsecond float64 `TimeMap` round-trip ULP
  drift; `PlotPane.set_cursor` avoids re-querying unchanged sweep pages on seeks/steps; and
  `Export Stimulus Grid…` / `remux_clip` now support active-low falling-edge TTL triggers, gap-aware
  pulse scanning, queued/hidden NWB channels, discrete session event sources (accepted TTL/sync
  pulses, trial segments, recorded messages, annotations), per-event trimmed clip export, B-frame
  tail preservation, and inter-trial camera gap masking (D-075, D-201, D-211, D-217).
- Full-scale multi-thousand-channel, multi-hour 50 kHz, multi-trial, and 16-camera sessions stay
  correct and responsive across import, alignment, editing, playback, export, and session
  persistence: sidebar group checkboxes batch as a single undoable command without `AutoTristate`
  leaf storms or channel-description ID mixups; `SyncWizard` preserves distinct target channels on
  multi-channel sources; `MessageStore` retains nonlinear exact/piecewise `TimeMap`s; opening a
  `.avv` or recovery snapshot resets the prior workspace first, while content-addressed
  `exact-sync-*.npz` sidecars reuse unchanged arrays, prune superseded files, and survive untitled
  recovery; `safe_channel_stem` supports `/` and Windows-unsafe channel names while `ChannelStage`,
  `in_place_import`, `channel_store`, `edit_cache`, and export workers bound open file descriptors;
  `extract_pulses` is vectorized and `TriggerCSVSource` streams chunks; `EditProgram.build` scales
  in `O(N × P)` across thousands of identity swaps; plot and `TimelineOverview` overlays binary-search
  visible spans, skip culled rows, and coalesce dense ticks; 3D suspect-frame scans include Z-axis
  jumps with unit-adaptive thresholds and cancellation; `infer_skeleton` supports up to 256 points;
  prop/wheel encoder lookups are `O(1)`; `PyAVReader` bounds per-stream decode threads and frame-cache
  bytes; and wide dialogs/panels (`MessagePanel`, `ChangesPanel`, `BatchImportDialog`,
  `ImportWizard`, `TriggerEvidenceDialog`, `StimulusGridDialog`, `SensorPropertiesPanel`) avoid
  `ResizeToContents` and per-keystroke rebuild stalls (D-087, D-088, D-107, D-170, D-201, D-216).
- Multi-hundred-ROI NWB and dense multi-plot sessions stay responsive throughout loading,
  playback, scrubbing, measurement, and mode switching: in-place `ExternalArray` columns share a
  single read-only `np.memmap` per dataset, `PyramidReader` caches channel layouts, `NWBRoiGridSource`
  reuses extracted segmentation masks across discovery/probe/reader workers with vectorized tile
  composition, wide 2D NWB matrices bound initial shown rows while keeping every channel in the
  inspector, plot rows skip hidden pyqtgraph menu construction and offscreen culling/X-link storms,
  `Overlaid` and `Heatmap` modes batch/vectorize dense traces, `ReadoutPanel` bounds mounted widgets
  and defers hidden-tab cursor updates, and group visibility Undo/Redo replays in a single batch
  (D-170, D-188, D-252, D-253).
- Channel-driven treadmill belts and spherical balls now sample at each camera's own presented
  frame exposure time (matching click-check residuals across staggered or multi-rate cameras),
  linearly interpolate belt displacement channels and SLERP synchronized ball quaternions across
  non-gapped intervals, honour live `TimeMap` reference baselines during motion calibration, cross
  closed-belt loop seams without box-bound trapping, pre-screen all 24 proper `SO(3)` axis
  permutations when fitting sideways/inverted ball sensors, keep open-belt boundary penalties
  independent of signed X pixel errors, and project neighbour-extrapolated 3D ladder guides through
  full camera lens distortion and TPS image corrections (D-163, D-164, D-227).
- The transport scrub bar now renders a single thumb-aligned groove with unioned source coverage
  (eliminating the misaligned double-bar blue bleed across overlapping sources), empty status clears
  hide `StatusLine` instead of showing a bare `Status:` prefix while restoring active background-job
  text after transient stall warnings, and UI-thread stalls across overlay painting, bulk channel
  visibility and gap updates, 240 Hz plot hover bursts, heatmap rendering, batch imports, large
  channel trees, `RegularTimes` overlay timing, and multi-part gap detection are eliminated (D-170).
- Dragging a page-clipped range marker on a plot preserves its off-page endpoint, moving a marker
  refreshes its exported camera frame snapshot, `Overlaid` and `Heatmap` plot modes sync immediately
  on channel hide, source removal, and pause while rendering timeline annotations and measure pins,
  `Previous / Next Suspect Frame` respects accepted identity swaps and hand corrections, `Reset
  Session` clears active ethogram bouts and transport shuttle/loop state while `Undo` restores full
  session state, and `.avv` schema v15 persists plot view mode and pinned rows.
- Detached workspace windows share all live playhead, shuttle, marker, and ethogram shortcuts;
  `Export` and `Help` menu items appear in the command palette and shortcuts table; `Export Trimmed
  Video Clip…` waits for a complete `I`–`O` range; and `Preferences` changes for A–B looping,
  autosave interval, default point labels, colour-vision-safe plot colours, theme/font menus, and
  high-bit-depth auto-levels apply immediately.
- Left/Right frame steps work again after alignment, keep the chosen timestamp, and act on the
  camera you clicked (D-246).
- A translation catalogue built with `lupdate` now applies; none ships yet (D-247).
- Custom timeline lanes draw in the real accent colour, and overlay labels are outlined.
- At the Extra large font size the Sources sidebar widens to fit its own controls instead of
  showing a permanent horizontal scrollbar.
- Quitting no longer prints a cache-lock traceback.
- Provisional frame-rate tracking overlays and 3D poses release their cached readers before
  rebinding to a camera's measured rate.
- Plot row close, Y-scale menus, and sliced gap markers stay scoped to their owning source when
  channels share a name, and large multi-channel loads cull offscreen rows before preparing the
  scene.
- Periodic untitled-session recovery autosaves run off the UI thread, and Open Ephys auxiliary
  channels retain non-SI units such as `Deg.` and `°C`.
- The alignment window's expanded options fit without a sideways scrollbar at larger text sizes
  on Windows.

## 0.1.13 — 2026-10-15

### Fixed
- Prop evidence stays visible across camera frames.

## 0.1.12 — 2026-10-15

### Added
- Ladder spacing supports first and last anchors and neighbouring rungs (D-239); belt and ball
  motion aligns to video.
- Physical bone thickness for tracked skeletons.
- 3D view tools match the video controls, with a separate body-part label switch (D-237).

### Changed
- Saved prop controls and persistence are unified (D-238).
- Exports keep complete clock mappings and source provenance (D-229).
- Cache generations are preserved across application processes (D-230).
- Validated cache reopens are faster.

### Fixed
- 3D reprojection draws even with the tracking points hidden.
- The AOL rig wheel's bar 0 is re-anchored as the analysis loads it.
- Session reset no longer logs disconnect warnings.

## 0.1.11 — 2026-10-11

### Added
- Streams recorded in parts load as one source, joined in place, with the gaps kept (D-217,
  D-219); streams stop where they have no data, and gaps can be collapsed for viewing (D-218).
- The status bar shows the cache size (D-215).
- Every interactive control either acts or says why it cannot (D-214).

### Changed
- The cache stores only what carries information and reads binary sources in place (D-216).
- Joined AOL camera trials play from their own files rather than a copy (D-216).

### Fixed
- Vicon subjects draw their own bones from the `.vsk` file (D-219).
- Plot Export opens, and Delete is offered only with a selection.

## 0.1.10 — 2026-10-07

### Added
- NWB files open as sessions — series, imaging and trials — including Zarr, legacy and streamed
  DANDI assets (D-188, D-193).
- A two-photon stack viewer with channel overlay, levels and centred averaging (D-186, D-192,
  D-194, D-195).
- Physical props: wheel, belt, ball and ladder in one Props inspector with versioned sidecars.
- Identity repair: declared identity groups, the braid view, accepted flips rebuilt into the
  cache, and a corrected export.
- Stimulus-aligned grid video export; DeepLabCut and Lightning Pose retraining bundles (D-198);
  one publication path for exports and an Exports inspector (D-197).
- Vicon C3D markers as native 3D points with a calibrated video overlay.
- Plots can be detached to a second display; sources and channels can be filtered.

### Changed
- The interface redesign (Phase 9): an inspector dock and rail, Tasks in the status bar, compact
  video headers and source cards, guided step panels, every number shown with a full stop, and a
  First Session Tutorial (D-167 – D-182).
- All derived data lives in one per-user cache folder; File → Cache deletes one trial's cache or
  all of it (D-160).

## 0.1.9 — 2026-09-14

### Added
- Alignment on evidence (Phase 8): trigger evidence from file to fit, the model ladder chosen by
  the evidence, a camera as a reference, and a non-modal evidence review (D-108).

### Changed
- A loader declares its zero instead of its placement; moving a source shifts it in time rather
  than stretching the session.
- Repaints no longer fork a process, and line fits no longer use SVD.

### Fixed
- Background-job completion handlers run on the interface thread.

## 0.1.8 — 2026-09-10

### Fixed
- Theme changes reach every surface; returning to the System theme works and pane boundaries are
  marked end to end.
- Every caller uses the shared feedback surfaces (D-107).

## 0.1.7 — 2026-09-08

### Added
- UX foundations (Phase 7): command bus with undo and hot exit, the Edit menu, overlay registry
  with View → Overlays, non-modal long work, presented errors, a settings schema with
  Preferences, rebindable shortcuts and a command palette, named window layouts, a
  colour-vision-safe palette, screen-reader names, and high-bit-depth display levels
  (D-087 – D-107).
- Fix Tracker: correct a predicted point by hand; corrections are kept beside the pose file and
  exported.
- Unsaved work is offered back at launch and never deleted.
- Snapshots compose a figure instead of grabbing the window.

## 0.1.6 — 2026-08-27

### Added
- Reset Session; independent zoom and pan per video; `CITATION.cff`.

## 0.1.5 — 2026-08-27

### Added
- Seek by clicking a plot.

### Fixed
- Workspace panes stay visible on small displays.

## 0.1.4 — 2026-08-26

### Fixed
- Held shortcuts no longer repeat toggling actions; sub-second budgets are timed with
  `perf_counter`.

## 0.1.3 — 2026-08-25

### Added
- Open Ephys messages from the original `.continuous` format.
- AOL extracted per-ROI optical-flow and motion-index metrics, and the video-extraction toolbox's
  per-camera exports (see the format contracts in the documentation).
- A skeleton is detected from pose geometry when none is declared.

### Fixed
- A seek is answered with its own frame.
- A malformed Open Ephys comment no longer costs the whole recording.

## 0.1.2 — 2026-08-10

### Fixed
- The 2D pose overlay paints on every camera, not only the first.

## 0.1.1 — 2026-08-09

First release after the 0.1.0 betas (`v0.1.0b1` – `v0.1.0b10`, August 2026). For earlier history,
see the git log.
