# Sessions, proxies, and the 3D view

The parts of day-to-day use that are not alignment, annotation, or import.

## Sessions

**File → Save Session…** (`Ctrl+S`) writes a `.avv` file recording which sources you loaded, their offsets and drift, any accepted mappings and the evidence behind them, your annotations and ethogram hotkeys, Arena ROIs and ROI physical calibrations, physical-pose mappings and live **Physical Animal Form** state, active plotted `prop_derived:*` and `physical_pose:*` traces (including visibility and pinned rows), synthetic operant TTL trigger configurations, a relinkable snapshot of session physical props, and the layout (saving in place once a session path is open). **File → Save Session As…** (`Ctrl+Shift+S`) writes a new `.avv` file, **File → Open Session…** (`Ctrl+O`) restores one, **File → Open Folder…** (`Ctrl+Shift+O`) scans and opens a recording folder, and **File → Recent Sessions** lists the sessions you opened last.

Use **File → Reset Session** (also the last button under **Open Files** on the **Sources** page) to close every
loaded source and clear annotations, messages, synchronization evidence, and timeline state before opening or dropping a
different recording. It does not modify your recordings, their cache, or an already-saved `.avv` file,
and **Edit → Undo** brings the workspace back.

A session stores *paths*, not copies. Your recordings stay where they are and are never modified,
which means a session is small and safe to share with a colleague — provided they can reach the
same files.

The session is also written automatically: periodically while you work, before the window closes,
and before a video pane is torn down. That last one is deliberate: losing a session
mid-experiment because a source was removed would cost everything since the last save.

### When files have moved

Opening a session whose files are no longer where they were shows the **Missing Files** dialog. Each
missing entry gets a **Browse…** button to point at its new location — locating one moved file
automatically resolves any sibling files that moved with the same folder — and the rest of the
session loads around anything still missing. A session with one moved file is not a broken session,
so it does not refuse to open.

## The cache

Imported data is cached in one folder of AvialSync's own, never beside your recordings: on macOS
`~/Library/Caches/avialsync`, on Windows `%LOCALAPPDATA%\avialsync\Cache`, on Linux
`~/.cache/avialsync`. Everything in it is rebuilt from your files when needed, so deleting it costs
only the time a re-import takes. Open Ephys and uncompressed NWB samples are read straight from your
recording rather than copied, and an AOL experiment's cameras play their trials from the trial files
themselves, so the cache holds little more than zoomed-out views and frame lists.
**File → Cache** offers four commands:

- **Delete Cache for This Trial** deletes the cached imports of every file in the loaded trial's
  folder, then reloads the trial from the original files. What you had open, your offsets, markers
  and unsaved changes all come back as they were.
- **Delete All Cache** deletes the cached imports of every recording you have opened.
- **Trim Cache** removes cached entries unused for 30 days or beyond 10 GB while leaving any
  currently open recording untouched.
- **Show Cache Folder** opens the folder in your file manager.

The status bar always shows how much disk the cache holds, as **Cache: 1.2 GB**, with a **⋯**
beside it holding the same File → Cache commands, so no single click there deletes anything. The figure is measured again whenever background work such as an
import or a deletion finishes.

![The File → Cache submenu](../_static/screenshots/feature_menu_file_cache.png)

Your own work is never in the cache: tracking corrections, identity swaps, custom markers and
physical props are saved beside the data they describe, and sessions where you save them. See
[Data handling](../technical/data-handling.md) for which file is which.

## Proxies

**File → Generate Proxy…** re-encodes the selected video so every frame is a keyframe. With
several cameras loaded, click the one you want first; with one, it is that one.

Scrubbing normally costs one seek plus however many frames sit between the nearest keyframe and the
one you want. On long-GOP footage — a transcode with 250 frames between keyframes — that is the
difference between instant and noticeably slow. In a proxy there is nothing to decode forward: a
seek costs exactly one frame wherever it lands.

Worth doing for long-GOP or heavily compressed footage. Not worth doing for all-intra recordings,
which are already every-frame-keyframe and where a proxy would only cost disk. The lab's own
high-speed footage is usually already all-intra.

A Save dialog asks where to write the proxy, suggesting `<name>_proxy.mp4` beside the source, and nothing is written until you choose. When it finishes, **Open Proxy** in the notification attaches the 720p 8-bit proxy in place onto that camera's existing pane while keeping its alignment `TimeMap` intact (measure spatial coordinates on the original file). Generation runs in the background with progress and can be cancelled, deleting any partial file so nothing is left behind that looks finished.

## The 3D tracking view

Any complete channel triplet named `point_x`, `point_y`, and `point_z` becomes one point in the 3D
pane. Incomplete triplets stay ordinary time-series plots.

- **Drag** with the left mouse button to orbit.
- **Wheel** to zoom.
- **Fit View**, or a double-click in the view, frames the current pose together with any visible 3D physical props and wheels (keeping scene bounds stable across `NaN` pose gaps), and **Top**, **Side**, and **Front** snap the camera to orthographic axis presets. Hide **Physical props** or **Wheel model** under **View → Overlays** when you want **Fit View** to frame the animal alone. Extrapolated ladder rungs, support bars, and derived behavioral arena zones draw dashed in 3D just as in 2D.
- Drag the vertical splitter to give the 3D pane or the videos more room.

The pane draws the pose at the current time only — it never scans or renders a whole trajectory on a
clock tick.

Connections between points come from the session when it declares a skeleton — for an AOL folder,
that is the `skeleton:` block in `trial_config.yml`. An AOL session that declares none falls back to
the rig's own chain, from one toe up the forelimb to the head bar and down the other side, using
only the body parts that session's EKS export contains. When neither applies, AvialSync detects a
skeleton from the movement itself: two markers that keep the same distance apart
however the animal moves are on one rigid segment, and those are the pairs it joins. A detected
skeleton is drawn **dashed**, thinning as it runs away from the topmost point, and the pane says
`detected` beside the point count — it is a reading of your data, not something the recording
claimed. Names are never used to decide anatomy. Use **Skeleton** in the **Display** popover below
the 3D scene to keep the detected skeleton (`Detected`), turn bones off entirely (`Off`), or return
to `Auto`, which prefers whatever the session declared.

## Two-photon imaging

Open an `.h5`, `.hdf5`, `.tif`, `.tiff`, or `.nwb` stack with **Open Imaging…** on the Sources page or
in the File menu, or drop it on the window. When camera videos are also loaded, the imaging pane
appears below the 3D view (or alone in that right media column). When no camera videos are loaded,
the empty video column hides automatically so the imaging viewer (alongside the 3D view if present)
expands across the full width of the upper media area above the plots, and opening a video later
restores the split. The viewer shows the frame whose acquisition interval contains the playhead,
matching the camera frame rule. The stack opens straight away with a reading of its dimensions: the
file's own
axis labels when they make sense, otherwise the largest dimension as time and a small one (up to
four) as channels, showing the first depth plane. When another reading is possible, **Axes** lists
each one by what it would mean — for example *Time 2000 · Channels 2* — and **Plane** picks the
depth plane; both are undoable and saved with the session. A stack whose format fixes its axis
order, as every AOL microscope source does, has no other reading and shows no **Axes** row. Only
what cannot be read off the file is asked: which dataset, when it holds several, and the frame
rate, when it records none (ImageJ's *fps* tag is a playback speed, not the acquisition rate).

The viewer and the stack's card on the Sources page show its acquisition rate, worked out from
the stack's own frame times rather than from a stated rate, so a joined experiment or a stack with
a pause reports what it actually ran at (*unknown* for a single frame). A session that names its
stacks, such as an AOL experiment, labels them by that name (*experiment_2 — 16 trials*) instead
of by file name. With several stacks open, the selector above the picture orders them by their first-frame time on the session clock and switches automatically to the stack covering the playhead as you scrub, play, or step frames across sequential Z-planes. Picking a stack while the playhead is outside its span moves the playhead to its first frame. How AOL trials, experiments and zebrafish behavior or two-photon sessions load is described under
[Supported formats](../formats.md).

- **Channel** lists each acquired channel by the name the file gives it (an OME channel name, an
  NWB optical channel or series, otherwise *Ch 1*, *Ch 2*, …). Its tick box chooses which recorded
  signals are drawn: tick one to see it alone, several to overlay them. Ticked channels are added
  together, so signal present in both appears white.
- **Colour** chooses either an additive fluorescence hue (green and magenta by default for two, a
  pair that stays distinct under colour-vision deficiencies) or a perceptual false-colour lookup
  table (**Viridis**, **Magma**, **Inferno**, **Turbo**) for single-channel ΔF/F inspection.
  Changing it never changes which data is shown, and `NaN` background pixels remain black.
- **Clip** highlights pixels at or below the display window's black point in cyan and saturated
  pixels at or above its white point in red, so over- or under-windowed somata are immediately
  visible. Moving the pointer over the image shows live `(x, y)` coordinates and raw plane intensity
  in the status row.

![Two-photon imaging viewer with perceptual Viridis lookup table, clipping indicator, and pixel readout](../_static/screenshots/feature_imaging_colormaps.png)
- **Brightness** and **Contrast** act per channel and report the effective numeric `[low .. high]` intensity window (with **Full range** probing finite `float32` bounds on ΔF/F or processed stacks). Both start from levels measured from the data, ignoring the brightest and darkest 0.5 % of pixels, and **Auto levels** measures again from the picture now shown and returns the sliders to the middle.
- **Average** and **Projection** summarize frames around the playhead: **Average** selects a centred window from **Off** up to ±15 (31 frames), and **Projection** switches between **Mean**, **Max**, and **Std** temporal projections across that span without shifting events in time.
- **All ROIs** overlays every segmented ROI polygon contour or bounding box on the imaging plane simultaneously, **ROI names** draws each ROI identifier beside its contour or active highlight (unchecked by default so dense segmentation outlines remain unobstructed), and a calibrated `µm` scale bar appears automatically when the stack declares physical pixel spacing.
- **Offset** and **Clock drift** place the stack on the session clock, like any other source.
- **Zoom** with the strip in the picture's bottom-left corner (zoom in, zoom out, reset, and **Pan imaging view**), or with the scroll wheel around the cursor. On camera panes, drag with the middle mouse button, hold `Ctrl` and left-drag, or toggle **Pan Videos** in the toolbar below the videos (where **Grid View** sits leftmost ahead of **Flag Frame**) to pan a magnified picture. On the imaging viewer, toggle **Pan imaging view** on the zoom strip to left-drag while magnified (`Escape` exits pan mode), or drag with the middle mouse button (`Ctrl`+left-drag and `Shift`+left-drag also pan). Double-click to fit the picture again. Each pane keeps its own zoom.

An NWB file opens each of its image series here. In NWB a `TwoPhotonSeries` or `OnePhotonSeries`
with a third frame axis holds depth planes, not channels, so AvialSync asks which plane to show;
NWB records each optical channel as its own series; series on the same imaging plane with the same
frame shape and frame times open together as the channels of one stack, so a green and a red
recording can be shown alone or overlaid like the channels of a TIFF.

A file with segmented cells (a `PlaneSegmentation`) also offers an **ROI grid**: every ROI as one
tile of a single picture, so hundreds of cells can be watched at once. When an image series on the
same imaging plane covers the ROIs, each tile is that movie's pixels around the cell. When it does
not -- patch-scanned recordings often store a movie for only one cell -- each tile is the cell's
outline lit by its ΔF/F (or fluorescence) at that moment, and the source list says so: it is a map
of the measured trace, not imaging. Levels, averaging, zoom and offset work on the grid as on any
stack. Clicking an ROI tile reveals and scrolls to its corresponding `roi<N>` trace in the plot
pane, and hovering an ROI trace in the plots outlines that cell's tile in the imaging viewer.

Display changes are undoable and saved with the session; the raw pixels are never changed. Only
the frames needed for the current picture are read from disk, so a stack does not need to fit in
memory.

## Plot navigation

Plots are a fixed oscilloscope-style window, not a scrolling strip. The trace fills left to
right and restarts at the left edge when the window completes.

- **Time span** sets the span, in `ms`, `s`, `min`, or `h` (scaling the spinbox step), alongside the
  logarithmic slider below the plots. Hold `Ctrl` (`Cmd` on macOS) and roll the mouse
  wheel over the plots to zoom the shared time span around the cursor, or drag with the middle mouse
  button (or `Shift`+left-drag) to pan horizontally without moving the playhead.
- Moving the pointer over a plot draws a synchronized hover hairline across visible rows and shows an inline value-and-unit readout on the hovered trace. Placing **Set Measure A** and **Set Measure B** from the right-click menu spans every visible channel and mode band (with draggable `A`/`B` caliper lines across `Stacked`, `Grouped`, `Overlaid`, and `Heatmap` modes), stays bidirectionally synchronized with the transport **A–B** loop markers (including **Clear Loop**), normalizes `t-` to `t+` in linear past-to-future order regardless of click order, and displays `Δt`, frequency (`Hz`), and `Δy` directly on the canvas.
- Hold `Alt` and roll the mouse wheel over a row to scale its vertical Y-gain, right-click a channel and choose **Set Y Range…** to enter explicit vertical bounds (or **Center** to re-center the visible time window on the playhead), and read the colour-scale range badge in the corner of **Heatmap** mode.
- Right-click any channel and choose **Pin \<channel\> to top** to keep a reference trace (such as a TTL line or
  wheel speed) fixed above the scroll area while scrolling through dozens of channels.
- The display-mode selector switches visible channels between **Stacked** rows (the default),
  **Grouped** signal bands (one independent-scale row per signal group, drawing overlaid traces for
  small groups and a 2D Viridis raster for dense ROI or electrode banks), **Overlaid** traces on one
  shared axis, and a 2D Viridis **Heatmap** carpet.

![Plot pane in Grouped mode with a pinned TTL reference row and synchronized Δt / Hz measure callout](../_static/screenshots/feature_plot_grouped_measure.png)

![Plot pane in 2D Viridis Heatmap mode with the Mode selector in the strip below the plots](../_static/screenshots/feature_plot_heatmap.png)
- The single slider below the plots sets the visible span and controls every row together. Rows do
  not zoom or scroll independently — they share one time axis because comparing them is the point.
- **Reset Plots** (`Ctrl+0`) returns to the full loaded timeline and refits every visible plot.
- **Fit Y** fits and holds the vertical range of every visible channel.
- The row-density selector sets one height for every row: Compact, Comfortable, or Large.
- The small **×** beside a plot hides that row, which also unchecks it in the left panel.

Everything drawn goes through a decimation pyramid, so a 180-million-sample channel draws one
column per pixel instead of attempting every point. Gaps in the data are drawn as breaks, and NaN
is skipped, never plotted as zero.

## Undoing what you did

**Edit → Undo** (`Ctrl+Z`) and **Redo** (`Ctrl+Shift+Z`) cover every change you make to a session:
an offset, an accepted mapping, a flagged frame, a channel you hid, a tracking correction, or a physical prop, arena ROI, or calibration edit. While an in-progress prop or wheel click draft has recorded clicks, `Ctrl+Z` pops the most recent draft click before touching earlier committed session edits, and pressing `Escape` while **Pan Videos** is temporarily active turns **Pan Videos** off first without discarding unfinished placement clicks. The Edit
menu names the specific thing it is about to reverse, so you can tell what `Ctrl+Z` will take back
before pressing it.

Loading a file is not an edit and does not enter the undo history. Neither does anything that only
affects appearance.

## Nothing blocks you, and nothing is lost on quit

AvialSync never puts a dialog between you and a file, and never asks you to save before doing
something else.

- **A damaged or partly-unreadable file still opens**, as far as it can be read, and reports what it
  could not read rather than refusing the whole thing.
- **Quitting always quits.** There is no "save your changes?" prompt in front of Open, a drag and
  drop, Open Recent, or the close button, and a wedged import cannot trap you in a window that
  refuses to close. A recovery snapshot is written on quit and on each autosave instead.
  **File → Recover Unsaved Work…** loads it back whenever you want it — greyed out, with the reason
  in its tooltip, when there is nothing to recover. Recovering loads the work as an unsaved session,
  so the title keeps its `[*]` until you save it somewhere you chose.
- **A launch is quiet unless you ask otherwise.** Because every quit writes a fresh snapshot, being
  told about it at launch means a notification to clear most times you start the application, so
  **Offer unsaved work at launch** under **Preferences → Storage** is off by default. Turning it on
  adds a line to the notification strip naming when the work is from, with a **Restore** button
  beside it; **dismissing that offer declines it without deleting anything**. Either way the
  snapshot is written, kept, and reachable from the File menu — the preference changes whether you
  are told, not whether you are protected.
- **Long work is never modal.** Imports, proxy generation, and exports report in the status area and
  **Tasks** in the status bar, with a cancel where the work supports one, and you can keep using the window
  while they run.

## Preferences

**File → Preferences…** — in the File menu on Windows, macOS and Linux alike, and on ⌘, / Ctrl+, —
collects everything configurable in one dialog, generated from the
application's own settings list, so each entry carries its explanation and its own **Reset to
default**. It holds the theme and font size, the interface density and how many Data Streams rows
each density shows before scrolling, optional text labels beside the video toolbar glyphs, the
inspector page shown at launch, the colour-vision-safe trace palette, whether the A–B range loops,
whether gaps without data are collapsed, the video timecode detail, tracking marker radius, pose
confidence threshold, motion trail length, whether body-part names are drawn by default, stimulus
blinker threshold and active-low polarity, whether display levels for high-bit-depth video are
chosen automatically, the remembered wheel setup (bar
count, units and radius), the autosave interval, and whether unsaved work from a previous run is
offered at launch. Installed plugins add their own tabs; see [Plugin settings](../plugins/settings.md).

![The Preferences dialog](../_static/screenshots/feature_preferences.png)

The View menu still offers theme, font size, and time display directly; they are the same settings,
not a second copy.

## Overlays on the video

**View → Overlays** switches every graphic drawn over a camera or 3D view: tracking points,
2D skeleton limbs, fading motion trails, low-confidence point cues, calibrated epipolar guide lines,
body-part names (off by default), the track legend, hand-corrected marks, hand-placed 3D markers,
the wheel model and hidden wheel bars, physical props, 3D reprojection, 3D reprojection skeleton,
3D body-part names (off by default), the camera name,
the timecode and format readout, the channel-coloured stimulus blinker circle (**Stimulus blinker**
and **Stimulus Blinker Channels**, also toggled by right-clicking any plotted channel and choosing
**Show Stimulus Blinker on Video**), and the 3× corner magnifier loupe shown while placing or dragging
markers, with **Show All** and **Hide All** at the bottom. Anything a
plugin draws appears here too — nothing is drawn over your footage that you cannot account for.

Right-click a video pane and use **Overlays on this camera** to override one camera without changing
the others; **Follow the View menu** puts it back. Overlay choices are remembered with the session.

![The View → Overlays submenu](../_static/screenshots/feature_menu_view_overlays.png)

Three entries are listed so the inventory stays complete, but are locked on and explain why in their
tooltips: the **“No Footage” placeholder** (hiding it would let an empty pane look like black
footage), **Fix Tracker handles** (shown only while Fix Tracker is active, so the mode always has
handles to drag), and **Export frame number** (captions each camera's source frame in composed
figure snapshots).

## Named layouts

**View → Workspace → Save Current Layout…** stores the window geometry, every splitter position, where the inspector panel is docked or floating, and
the selected inspector page under a name, and picking that name later restores it. By default, the
workspace gives the upper visual media row (**Videos** + **3D** or **Imaging**) a `68:32` height
share above **Plots** (ignoring stale plot-dominated saved splits below `55 %`), while named
workspaces preserve any custom arrangement you save — whether tall plots for aligning two recordings
or tall video for checking a tracking overlay — so you do not rearrange the splitters each time.

A layout belongs to you and your screen, not to the recording, so workspaces are kept with your
application settings rather than in the `.avv` file. **Delete Layout…** removes one.

**View → Detach Plots**, **View → Detach 3D View**, and **View → Detach Imaging** move those panes
into separate windows for multi-monitor rigs; right-clicking a camera offers **Detach this camera**
and **Move Camera Left / Right** (or `Alt`+drag a camera tile) to reorder the grid, and **View →
Inspector → Pop Out Page** opens a secondary inspector window (for example **Values** or **Edits**
beside **Sources**). Per-camera zoom/pan and 3D camera orientation are saved with the session and
with named workspaces. If a panel ends up somewhere you cannot reach — floated onto a screen that
has since been unplugged, say — **View → Bring Panels Back** re-docks every panel and moves any
stray window back onto this screen.

## Time display

**View → Time Display** chooses how times are written in the time readout, the plot axes, and the
**Log** and **Edits** tabs: **Relative (HH:MM:SS)** from the start of the recording, **UTC**, or
**Local time of day**. It changes the label only; the shared timeline and every alignment stay as
they are. A recording folder that declares its own wall clock switches the display to
UTC when it opens.

## Finding a command

**Help → Commands…** opens a searchable list of everything the application can do, with each entry's
current shortcut beside it. Type part of a name to filter. It is built from the live menu actions,
so it cannot list a command that does not exist or miss one that does — useful for the overlay
switches in particular, which are otherwise three levels into a menu.

![The command palette](../_static/screenshots/feature_command_palette.png)

## The Help menu

- **Review Workflow…** opens a checklist for checking timing, alignment, and observations.
- **Commands…** (`Ctrl+Shift+P`) and **Keyboard Shortcuts…** (`F1` or `?`) are described above and below.
- **First Session Tutorial** opens the step-by-step tutorial for a first recording session.
- **Documentation** opens this site.
- **Report a Problem…** copies this build's version details to the clipboard and opens the issue
  tracker, so you can paste them into the report.
- **Check for Updates** opens the changelog. The installers are not code-signed and do not update
  themselves.
- **Cite AvialSync…** shows the citation for the release you are running.
- **Diagnostics…** shows what this machine reported: the decoder, the platform, and any plugin that
  failed to load and why.
- **About AvialSync** shows the version and licence (in the application menu on macOS).

## Keyboard shortcuts

**Help → Keyboard Shortcuts…** (`F1` or `?`) lists every registered shortcut, grouped by category, read from the
actions themselves — so it is accurate for the version you are running, unlike a list in a
document that drifts. **Shortcuts can be rebound there**: your choice is stored per action and
layered over the default, so a later release that changes a default still reaches you if you never
expressed a preference for that one.

The ones worth knowing without looking:

| Key | Action |
|---|---|
| `Space` | Play or pause |
| `←` / `→` (or `,` / `.`) | Step back or forward one frame |
| `Shift+←` / `Shift+→` | Jump back or forward one second |
| `J` / `K` / `L` | Shuttle reverse, pause, or shuttle forward (`0.25×`–`8×`) |
| `M` / `Shift+M` | Flag the current frame, or mark the active A–B loop as a range |
| `Alt+←` / `Alt+→` | Jump to the previous or next annotation marker |
| `1`–`9` | Trigger configured ethogram point or start/stop bout labels |
| `Ctrl+[` / `Ctrl+]` | Jump to the previous or next suspect pose frame |
| `Ctrl+S` / `Ctrl+Shift+S` | Save Session in place, or Save Session As… |
| `Ctrl+Shift+O` | Open Folder… |
| `Ctrl+E` | Export snapshot |
| `[` and `]` (or `I` and `O`) | Mark or clear the start and end of an A–B range |
| `F11` (`Ctrl+Cmd+F` on macOS) | Toggle fullscreen on the active video |
| `Ctrl+Z` / `Ctrl+Shift+Z` | Undo, redo |
| `Ctrl+Shift+T` | Fix Tracker |
| `Ctrl+Shift+←` / `→` | Nudge the selected source earlier or later |

`Ctrl+V` and `Ctrl+D` are deliberately *not* bound to opening files — those belong to paste and
duplicate everywhere else, and rebinding them would be a trap. Opening uses `Ctrl+Shift+V` for video
and `Ctrl+Shift+D` for data.

## Appearance

**View → Theme** offers System, Dark, or Light. **View → Font Size** offers System, Small, Medium,
Large, and Extra large.

![The same session in the Light theme](../_static/screenshots/feature_light_theme.png)

System follows your desktop, including a change you make while AvialSync is running, and switching
back to System from Dark or Light hands the appearance to your desktop again.

A switch reaches everything on screen: the plot background, axis lines, tick numbers and axis
titles, the playhead, trace and marker colours, the 3D pose view, the pane boundaries you drag, and
the controls the operating system draws for us — scroll bars, check boxes, drop-down lists, and the
window frame.

These change colours and text only. They do not reset or reinterpret your shared time, seek bar,
plot navigation, playback state, layout, or loaded data — an appearance change is never allowed to
disturb what you are looking at.

Text drawn over video is the one deliberate exception: the camera label, the on-screen readout and
the "No Footage" placeholder stay light on a dark backing in every appearance, because they sit on
your footage rather than on an application surface. A video frame does not get lighter because the
application did.

Trace colours come from a palette checked in colour-blindness-simulated space, and colour never
carries meaning on its own — a trace is always identified by its label as well. If you prefer the
older colours, turn off **Colour-vision-safe trace palette** in Preferences.
