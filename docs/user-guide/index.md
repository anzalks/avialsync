# User Guide

## Main areas of the window

- **Videos** show each available camera at the selected experiment time in the dominant upper media
  area (`68:32` default height above **Plots**). Four or more cameras open automatically in a
  `2 × 2` **Grid View**, while fewer cameras share a single row. Each pane shows the camera name,
  current time and frame number, resolution, and bit depth. Switching **Preferences → Overlays →
  Video timecode detail** to **Full** adds timestamp-derived CFR/VFR rates, nominal container rate,
  codec, pixel format, and file size.
- **3D Tracking** shows complete XYZ tracking points and physical props beside the videos at the
  same experiment time. Drag the vertical splitter handle to give either view more space. When an
  imaging stack is open with no camera videos, the empty video column hides so the imaging viewer
  expands across the full upper media width.
- **Plots** show sensor, electrode, and tracking values in a fixed oscilloscope-style time window.
  The trace grows from left to right and starts again at the left edge when the window completes.
  Set **Time span** in `ms`, `s`, `min`, or `h` (scaling the spinbox step), or drag the logarithmic
  slider to sweep the shared visible span across the timeline.
  Left-click a trace to move the shared playhead to that exact time across every view.
- **Data Streams** shows when every loaded file is available. A coloured span means the source has data, and an empty span means it does not. A session made of trials adds a **Trials** lane, and its trial boundaries are drawn dashed on every plot row. Each stream is empty between trials where it recorded nothing, and a dropout inside a trial is marked in the **Data gaps** lane instead. Hold `Ctrl` (`Cmd` on macOS) and roll the mouse wheel over **Data Streams** to zoom the overview around the pointer, click inside the visible page window to move the playhead there, or drag the page window to pan across the zoomed span.
- **View → Collapse Gaps Without Data** (on by default; also **Preferences → Playback**) draws the
  time no loaded source recorded anything in -- between trials, or between files hours apart -- as
  a double dashed break. The time bar, Data Streams, the plots and playback skip it, so you never
  scrub through minutes of nothing; a plot's time axis jumps across the break. It is only a view: every time shown, exported or saved stays the true time.
  Turn it off to see each gap at its real length.
- **Shared time bar** moves every view together. Press `J`, `K`, or `L` to shuttle reverse, pause, or shuttle forward across `0.25×`–`8×` (with a reverse direction badge shown while reversing), or type a target timestamp (`s`, `MM:SS.mmm`, `HH:MM:SS.mmm`, or `UTC` / local wall-clock time) into the time readout to jump directly there.
- **Left panel** has a page rail with **Sources** (files, visibility, offsets, properties),
  **Values**, **Log** (prose the recording itself carries), **Edits** (everything you
  flagged, labelled, or corrected), **Props** (physical apparatus), and **Exports** (every export
  command in one place). Every page name is shown
  in full; on a short window the rail scrolls. Up and Down move between pages, and
  **View → Inspector** or the command palette opens any of them. The last page used is restored
  next time.
- **Open Files** at the top of the Sources page lists every way in, one button each: **Open Videos…**, **Open Sensor/Ephys Data…**, **Open NWB…**, **Open Imaging…**, **Open Session…**, **Align recordings…**, and, set apart, **Reset Session** (with a **Hide** / **Show** toggle once recordings are loaded so the source cards get the vertical room, re-expanding automatically when sources are cleared). **File → Open Folder…** (`Ctrl+Shift+O`) scans and opens an entire recording directory, and the empty-window drop screen offers **Open Videos…**, **Open Sensor/Ephys Data…**, **Open Folder…**, **Try the demo session**, and **Recover Unsaved Work…** (when a recovery snapshot is present).
- **Tasks** opens from the status bar and lists what is loading, with a cancel where the work
  supports one.
- The left panel is a dock: drag its title to the other side of the window, float it onto a
  second display, or close it. **View → Inspector → Show Inspector Panel** brings it back, and
  **View → Bring Panels Back** re-docks it if its display is gone. Its place is remembered.
- An empty page says what will fill it: **Values**, **Log**, **Edits**, **Props** and
  **Tasks** each name what appears there and, where one menu command fills it, offer that command.
  Guided panels (wheel and prop placement, identity review, alignment) show one step at a time:
  one sentence, a bold next action, rarer and destructive choices in **⋯**, detail behind
  **More…**, and **Learn more** linking to this guide.

  ![The Tasks popover, opened from the status bar](../_static/screenshots/feature_tasks_tab.png)
- **Tasks lists everything the application is doing** — imports, session saves and loads, proxy
  builds, every export, and the metadata probe each video runs when it opens. A job that has gone
  quiet for longer than it should is marked *not responding* rather than left looking busy, which
  is the difference between slow and stuck.
- **The line at the bottom of the window** is where results appear: a finished export, a generated
  proxy, a file that could not be read. Successes clear themselves; anything you need to act on
  stays until you dismiss it. If more than one arrives at once, a count beside the message says how
  many are waiting and Dismiss brings up the next, so nothing is lost by being second. Successes do
  not queue: importing three files leaves one line, not three to clear. Failures keep their
  technical detail behind **Show details**.
- **Unsaved work from a previous run** is always saved to a recovery snapshot and reachable via
  **File → Recover Unsaved Work…** (optional launch-time offer under **Preferences → Storage**; see
  [Nothing blocks you, and nothing is lost on quit](sessions-and-media.md#nothing-blocks-you-and-nothing-is-lost-on-quit)).
- **A command that cannot run yet is greyed out, with the reason in its tooltip.** Nothing accepts
  a click and then tells you it could not act on it.

## Where the detail lives

- Importing tables — separator, time format and unit, timezone, sentinels:
  [Tutorial: import sensor and recording data](../tutorials/importing-data.md)
- Aligning recordings: [Tutorial: align recordings](../tutorials/synchronization.md)
- Flagging frames and exporting: [Tutorial: flag frames and export](../tutorials/annotating-and-exporting.md)
- Fixing a tracker that swapped animals or left/right points, step by step:
  [Tutorial: fix switched identities](../tutorials/fixing-identities.md)
- Sessions, proxies, the 3D view, plot navigation, shortcuts:
  [Sessions, proxies, and the 3D view](sessions-and-media.md)

Click a camera picture to make it the target for **Left/Right** frame stepping and return
keyboard control from an editor to playback. With no camera selected, stepping advances across the
visible cameras' frames, coalescing co-exposed cameras within 1 ms so hardware-triggered rigs step in
lockstep across every camera, overlay, 3D pose, imaging plane, plot cursor, and **Values** readout.
An aligned camera steps along its own mapped frame timestamps, including when another camera has a
different frame rate.

The **Values** page lists live playhead readouts only for currently visible cameras and plotted channels, grouped using the same signal hierarchy as **Sources** and the **Grouped** plot mode. Large banks (such as multi-hundred-ROI or multi-electrode groups) summarize `μ [min…max]` on their collapsible header row so the inspector stays compact and readable, and an active **A–B** interval adds Δt, frequency (`Hz`), and per-camera elapsed frame counts between `A` and `B`.

![The Values inspector page showing camera frame indices, grouped channels, and a collapsed 8-ROI bank summary](../_static/screenshots/feature_values_grouped.png)

## Aligning recordings

Three routes, in the order to try them — all covered field by field, with annotated screenshots, in
[Tutorial: align recordings](../tutorials/synchronization.md):

- **Offset** (left panel, per source) shifts a recording along the shared timeline in seconds. **Align → Nudge selected source earlier / later** (`Ctrl+Shift+Left` / `Right`) shifts the selected camera or imaging stack by one frame (or a sole loaded sensor by one sample interval when no camera is open) without leaving the keyboard.
- **Clock drift** (left panel, per source) corrects a clock running fast or slow relative to master
  time, in milliseconds per hour (ms/h): a camera with a clock drift of +54 ms every hour is set to
  +54 ms/h. Hover the field to see the same clock drift in frames per hour. Reach for it when recordings
  agree at the start and separate by the end — a fixed offset cannot express that.
- **Tracking sources** take an offset and drift like any other source, and the overlay and 3D view
  move with them as you type. A 2D overlay whose frame numbers fit its camera is timed by that
  camera's own frames instead: its fields are greyed out, and the tooltip names the camera to move.
- **Align → Align recordings…** fits the mapping from TTL pulses or frame triggers. Choose reference and target evidence, set the **TTL high threshold** (or tick **Event timestamps** when the reference is already a list of event times), and leave **Alignment strategy** (under **More…**) on **Automatic** unless you have a specific reason to override what the evidence supports. **Exact index** is valid only when each recorded frame has a corresponding event, not merely when an exposure was requested. Choose **Preview alignment**, inspect the matches and residuals, optionally toggle **Preview on timeline** (or **Check alignment**) to inspect the unaccepted fit live on the video panes and plots with automatic restoration on cancel, then choose **Apply alignment**. Nothing is applied permanently until you accept it.
- **Align → Align Camera Frame Timings…** inspects per-camera frame-timing sidecar `.txt` or `.csv`
  files (detected automatically when opening or dropping videos, such as `*-relative times.txt`),
  switches timing files or units, or returns a camera to its container presentation timestamps.

## Messages the recording carries

Many acquisition systems store prose alongside the samples — a note typed while the animal was
running, a line the software wrote when the session started. The **Log** tab lists whatever
the loaded files carry, placed on the shared timeline, and **Data Streams** shows them in its
**Log** lane.

![The Log tab: (1) one untimed note above the table, and (2) four timed messages with their source and text](../_static/screenshots/guide_messages_tab.png)

*The messages in this image are generated for it — the source is called `synthetic_rig_log.txt` — not read from a recording. The untimed note sits above the table, as described below; the four timed rows are placed on the clock.*

- **Messages are read-only.** They belong to the file and cannot be written back to it, so no cell
  in this tab can be edited. This is the difference from what the **Edits** tab holds, which is
  yours: authored, editable, and exported as your own work. The two never mix, so an exported
  annotation always says a person wrote it.
- **Selecting a row seeks the timeline** to that moment, the same as clicking a plot.
- **The filter box** narrows the list by message text, source, or stream name.
- **Notes with no time appear above the table**, not in it. A file header or a comment appended
  after the recording stopped has no place on the clock, and pinning it to the start would make it
  read as a description of the first sample.
- **Correcting a source's offset moves its messages with its samples**, because a note and the
  trace it describes are evidence from the same clock.

If the tab is empty, the loaded files carry no prose — or they were imported before AvialSync read
it, in which case re-importing once picks it up. See
[Troubleshooting](../troubleshooting.md#the-log-tab-is-empty).

## Flagging and exporting

Covered in [Tutorial: flag frames and export](../tutorials/annotating-and-exporting.md).

- **Flag Frame** (`M`) records the current time *and*, for every loaded camera, that camera's exact
  frame index and presentation timestamp — which is what makes the export usable as a pose-model
  corrections list.
- Right-click a plot to add a marker at that moment without moving the playhead first.
- The **Edits** tab lists what you flagged; double-click a label to name it.
- **File → Export Changes…** writes your annotations, and any corrected pose data, out.
- **File → Export Annotation Grid…** (also in **Edits** and **Exports**) writes flagged frames and
  annotated segments (all or filtered by label) as a multi-column comparison grid MP4, separate
  trimmed clips per event, or aligned frame images (`.png`).
- **File → Export Snapshot… / Export Trimmed Video Clip… / Export Data Slice…** cover images, media, and signals.
- **File → Export Stimulus Grid…** makes an event-column MP4 (or separate trimmed clips per event)
  from rising or active-low falling TTL edges or discrete session triggers, with a row per chosen
  camera and imaging stack, and a full-width band per chosen sensor group underneath (every event
  overlaid, the mean bold). Choose the output frame rate and playback speed to slow high-speed
  footage. See the [illustrated export walkthrough](../tutorials/annotating-and-exporting.md#export-an-event-aligned-video-grid-with-its-ttl-trace).
  Clips are copied rather than re-encoded where possible, and multi-camera folder exports assign
  distinct, non-overwriting names per camera.

## Useful controls

Controls sit with what they act on. Under the videos: **Grid View**, **Flag Frame**, **Pan Videos**,
**Fix Tracker**, **Add 3D Marker**, **Tracking points**, **Show Original Tracking**, **Snapshot**,
**Fit All Videos** and **Fullscreen** — glyph buttons by default (except the **Tracking points**
and **Show Original Tracking** checkboxes), with optional text beside them under **Preferences →
Appearance → Show text labels on video toolbar**. Hover any control for its name and shortcut.
The strip under the plots (wrapping cleanly onto two rows on narrow panes) holds the visible page
readout, **Time span** and its logarithmic slider, the plot display mode (**Stacked**, **Grouped**,
**Overlaid**, or **Heatmap**), **Fit Y**, row density (Compact, Comfortable or Large), and **Reset
Plots**. Data Streams has a **Hide** control above its lanes.
Its lane labels shorten when space is tight; hover to read the full name. Compact density shows
up to ten lanes at once, then scrolls vertically. **Preferences → Appearance** sets the Data
Streams density and the visible-row limit for each density.
Numbers use a full stop as the decimal separator everywhere, whatever your system's region
settings, and spin boxes accept it the same way; imported files are still read in their own
format.
The playback row holds back/forward jumps, frame steps, **Play**, editable time, the scrubber,
end time, loop controls and playback rate. Holding a step or jump button (or the `Left`, `Right`,
`Shift+Left`, and `Shift+Right` keys) repeats continuously, scaling `Shift+Left` and `Shift+Right`
jumps by the active playback rate while playing. With no video open, the frame steps (and the Left
and Right keys) walk the imaging stack's frames across sequential Z-planes, or the plotted samples
when there is no imaging. The status bar reports activity and short status
messages. Hover over a glyph button to read its action name. Physical props are managed in the
**Props** tab; see [Physical props](#physical-props).

Before anything is open, the drop area takes almost the whole window and the empty plot and Data
Streams areas stay small. The layout you had comes back when the first recording opens.

- **Flag Frame** creates an annotation at the current time. It appears in the **Edits** tab
  alongside any tracking corrections you have made.
- **Snapshot** writes a figure of the current moment for notes or reports: the cameras laid out
  as the video grid shows them, the 3D pose, the imaging picture, and the whole channel stack
  including rows you would have to scroll to see. Each camera keeps its place and size in the
  grid and shows exactly what its pane shows -- its zoom, pan and display levels -- at one shared
  resolution, so a zoomed camera is never a stretched low-resolution copy beside the others. The
  letterbox around a picture is left empty, and the zoom readout drawn on screen goes into that
  camera's caption beside its frame number, timecode and format.
- **Display levels** sit beside each camera's zoom buttons (the half-filled circle): black point,
  white point and gamma for that camera alone, with **Auto** to fit them to the frame on screen
  and **Full range** to undo them. The button stays pressed while a camera is adjusted, so an
  adjusted picture is never mistaken for the raw one. The same controls appear in the inspector
  for the selected camera. Changes can be undone, are saved with the session, and show in
  snapshots and exported clips; the recording itself is never changed.
- **Fullscreen** expands the selected video view.
- Each camera shows its name at the top left of the picture and, at the top right, its time and
  frame number with its resolution and bit depth beneath. A long name shortens first, and on a
  narrow pane the readout wraps rather than running off the edge. **Preferences → Overlays →
  Video timecode detail** switches to the full block with rate, codec, pixel format and size, and
  **View → Overlays** hides either. One or two cameras are sized to their picture's shape instead
  of sitting in a black field, and opening four or more cameras switches **Grid View** on
  automatically so a `2 × 2` grid fills the upper media area (toggling **Grid View** manually keeps
  your choice).
- A camera's properties (container, codec, resolution, bit depth, pixel format, rates, frame
  count, duration) open from its card's quality badge, from **Properties** in the card's **⋯**
  menu, or by right-clicking the picture and choosing **Properties…**; the import report follows
  them. The bit depth shown is the decoded frame's own.
- **Fit All Videos** (**View → Fit All Videos**, `Ctrl+Shift+0`) sets every camera back to its
  whole frame: zoom 1.00×, no pan. Each camera's own reset button does the same for one camera.
  **Fit Y** under the plots is different: it fits the plots' vertical range.
- Set **Time span** in `ms`, `s`, `min`, or `h` (scaling the spinbox value and step), or drag the
  logarithmic slider in the same strip across the loaded timeline. It controls every row; rows do
  not have separate scroll or zoom controls. The number updates immediately, plot refreshes are
  capped at the display cadence while dragging, and the final value renders on release, so rapid
  adjustment does not queue redraws.
- Select the small **×** beside a plot to hide it. This unchecks the same channel in the left panel.
- Unchecking a video or plot keeps it loaded but hidden through window resizing, grid changes, and
  fullscreen toggles. Hidden videos are paused until shown again, then resynchronize automatically.
- **Reset Plots** under the plots (also **View → Reset Plots**, `Ctrl+0`) expands the shared plot
  window to the full loaded timeline and refits every visible plot.
- The row density selector sets the height of every plot row at once: Compact (the default, so more
  rows fit), Comfortable, or Large.
- Each row's hide button appears when the pointer is over the row or the button has keyboard
  focus; right-click a row and choose **Hide** for the same command. Every trace is named in its
  own row's gutter, so colour is never the only way to tell traces apart. The gutter says what the
  axis is, the channel and its unit; the tick numbers give its range. The unit is the one the file
  declares -- µV or mV for electrophysiology, deg and rpm for an encoder, px for 2D tracking --
  unless you set one in the import wizard, which wins. A channel whose file declares none shows
  its name alone. The **Values** page uses the same units.
- On a short window or with a large font, the video, plot and Data Streams column scrolls
  vertically instead of the window refusing to shrink.
- The playback row's loop buttons mark an A/B range for inspection or export: **Set In** (`[` or `I`)
  and **Set Out** (`]` or `O`) at the playhead; **Clear Loop** removes it. The rate selector sets
  playback speed. The scrubber shows loaded coverage, annotation ticks and the active loop span.
- After accepting exact frame-trigger alignment, exact scrubs, pause, and frame-step land on those
  trigger timestamps for every synchronized video.

Use tooltips by resting the pointer over any button if you are unsure what it does.

When AvialSync finds a data-quality or alignment issue for a loaded source, its card shows a
native status icon beside the source name. Hover it for a summary and select it for the file's
properties and full issue details. A source with no accepted alignment carries one, for example:
it says the source sits on the master clock by its own timestamps alone, which is right when the
hardware shared a clock and a guess when it did not. A tracker card can also show **Swaps: N**, the
number of accepted identity corrections.

![A video card with its status icon, and a tracker card showing Show overlay, Show plot, and the swap count](../_static/screenshots/tracking_source_card.png)

1. **Show overlay** draws the tracker on its camera. 2. **Show plot** adds its coordinate channels to
the plots. 3. **Swaps: N** is the accepted identity corrections. 4. The status icon on the video card
opens that source's details. The tracker's landmarks are listed under the header, grouped by animal
when the file names its individuals.

## Correcting a tracked point

Pose estimates are sometimes wrong: an occluded nose lands on the wall. Select **Fix Tracker** under the videos, or **Edit → Fix Tracker**
(`Ctrl+Shift+T`), to correct one by hand.

![Fix Tracker on: the button is lit and the markers carry drag rings](../_static/screenshots/identity_fix_tracker.png)

- Every video view accepts corrections while the mode is on, and playback stops so the frame you
  are aiming at stays still.
- Drag a marker to where the body part really is. The correction applies to that one frame of that one point, while every other frame keeps the prediction it had.
- Right-click a camera view while **Fix Tracker** is active to **Place missing point here** for an unpredicted landmark, **Set to missing (NaN)** (or press `Delete` / `Backspace`) when a landmark is occluded rather than forcing it onto a wall, **Revert to prediction**, linearly **Interpolate** across a short `NaN` gap between two valid frames, or filter **Visible body parts** across all cameras.
- A corrected coordinate is drawn with a dotted ring, so a hand correction is never mistaken for
  model output. Turn the ring off under **View → Overlays → Hand-corrected marks** if you want to
  see the result plainly.
- **Edit → Undo** (`Ctrl+Z`) reverses corrections one drag at a time.
- **Edit → Previous / Next Suspect Frame** (`Ctrl+[` / `Ctrl+]`) scans imported pose tracks in the
  background for low-confidence dips and abrupt jump spikes and seeks straight to each candidate.
- While placing a 3D marker or dragging a point in **Fix Tracker** on a calibrated rig, AvialSync
  projects dashed epipolar guide curves into the other cameras and shows a 3× corner magnifier loupe
  for sub-pixel placement.
- Zooming with the wheel and panning with the middle mouse button, `Ctrl`+left-drag, or **Pan
  Videos** keep working while the mode is on.

![Fix Tracker with the 3× corner magnifier loupe, low-confidence dashed ring, motion trails, and calibrated epipolar guide curves across partner cameras](../_static/screenshots/feature_pose_loupe_epipolar.png)

### Fixing switched identities

Use **Edit → Fix Identities…** when the tracker starts following the wrong animal or confuses two keypoints such as left and right wrists. The panel docks beside the video and shows a **Source** selector whenever two or more 2D pose files are loaded. Choose a **Group** (animals, left/right, or one you declare with **New group…**), then one body part or **All parts**, and press **Find swaps**. The braid shows where trajectories approach, and the separation trace below it shows why a crossing might be plausible. Proposals never change data. Choose one in **Crossing** (or step through crossings with `Alt+Up` and `Alt+Down`) to seek the video to it, nudge it with **−1 frame** / **+1 frame**, loop it with **Play ±2 s**, and accept it with **Apply swap** (`Ctrl+Return`). **Remove swap** reverses the swap in force at the playhead, and **Remove all swaps** clears the file. The [tutorial](../tutorials/fixing-identities.md) walks through every control with images.

![The Fix Identities panel with a crossing selected](../_static/screenshots/identity_crossing.png)

Drag a line after a crossing into the other lane to accept a swap from that frame onward. The drag snaps to the evidence node. Drag an accepted crossing back to remove that event, or use **Edit → Undo**. The viewer reads an edited cache generation after acceptance; the original pose file and imported cache stay untouched. **View → Show Original Tracking** temporarily shows the model's imported prediction for comparison; turn it off to return to the edited view. This view choice is saved with the session. Accepted swaps also appear in the Data Streams identity lane and the **Edits** tab.

### Reviewing and exporting what you changed

The **Edits** tab lists everything you have authored in the session in one place: flagged frames, labelled ranges, hand-placed 3D markers, corrected tracking points, accepted identity swaps, saved physical props (wheels, ladders, belts, balls, and arenas), arena ROIs, and ROI physical calibrations or physical-pose mappings, with an **Ethogram (1–9)** hotkey strip above the list (including `.avv`-saved mutual-exclusion bout groups `A`–`D` and per-bout cancel buttons) and kind and text filters for review. Each row names its recording or apparatus and what changed, including the body part, coordinate, and video frame for a point correction.

![The Edits inspector page with Ethogram 1–9 hotkeys, kind/text filters, and annotated events](../_static/screenshots/feature_changes_ethogram.png)

- Select a row to revisit it. For timed edits, AvialSync seeks to that frame, selects the camera, and rings a corrected point for a few seconds. For a physical prop, arena ROI, or physical calibration row, selecting it opens and focuses the corresponding inspector page or dialog.
- Use the inline editor below the table (or double-click an annotation's detail) to update a marker's **Label**, **Comment**, `t_start` / `t_end` span, or 3D marker name in one undoable step.
- **Delete** removes all selected annotations, 3D markers, identity swaps, physical props, arena ROIs, or calibration mappings (or restores selected corrected points to model predictions) in one atomic undoable batch (`Ctrl+Z`).

**Export…** in that tab, or **File → Export Changes…**, writes your work out. Only recordings and
apparatus with something to export are listed, each with a destination already filled in beside the
data it came from, which you can edit or choose with **Browse**. Up to five kinds of output can be
written:

![Export Changes listing annotations, edited pose copy, retraining set, 3D-to-2D reprojected CSVs, and 3D/2D physical-prop tracking CSVs](../_static/screenshots/feature_export_changes_dialog.png)

- **Annotations** — an 8-column CSV (`label`, `comment`, `t_master`, `video_path`, `frame_index`, `media_timestamp`, `t_end`, `duration_s`) with one row per flag or range bout and camera.
- **Edited pose data** — one full copy of the pose file with your corrections and accepted identity swaps applied, for analysis. It is offered even if a swap is the only edit. The scorer name is marked so the file never reads as raw model output, and a corrected
  point's likelihood is set to 1.0 so that code filtering on likelihood does not throw your
  correction away.
- **Retraining set** — choose DeepLabCut or Lightning Pose (single view), enter the scorer used by
  your project, and choose a new export folder. Copy that folder's *contents* into the project root.
  DeepLabCut puts `CollectedData_<scorer>.csv` beside the extracted PNGs in
  `labeled-data/<video>/`; Lightning Pose puts `CollectedData.csv` at the root and the PNGs in
  `labeled-data/<video>/`. The CSV's image paths resolve from that root. Multi-animal pose keeps
  its `individuals` header in the DeepLabCut profile. Every body part on a corrected frame is
  written, including unchanged model predictions, so review those predictions as training labels.
  This export is off by default. A missing frame, image write failure, or coordinate outside its
  image leaves no partial folder. The sibling `_avialsync.json` lists the frames, body parts, and
  label counts. DeepLabCut still needs its CSV-to-H5 conversion before training.
- **3D-to-2D reprojected pose (`<Stem>_reprojected.csv`)** — one drop-in per-camera 2D CSV when 3D
  pose points and a camera calibration are available. Existing DeepLabCut / Lightning Pose headers,
  `scorer`, `likelihood`, smoother columns, and unselected 2D landmarks are preserved verbatim while
  selected `(point, x)` and `(point, y)` cells are replaced with depth-gated camera projections;
  provenance goes into the companion `_avialsync.json`. Use **Pick Reprojection Markers…** inside the
  dialog (or **Edit → Pick Reprojection Markers…**) to choose which 3D markers project per camera;
  your selection is undoable and saved in `.avv` sessions (following relinked cameras when reopened).
- **Physical-prop tracking (`<Prop>_prop_3d.csv` and `<Camera>_<Prop>_prop_2d.csv`)** — frame-matched
  3D landmark trajectories or single-camera kinematics CSVs (with `fnum`, `<feature>_x/_y/_z`,
  optional derived kinematic channels, and master `time_s`) and per-camera 2D DeepLabCut-layout
  projections for wheels, ladders, treadmill belts, balls, and all 14 arena shapes. Props with
  explicit feature selections, bound sensors, or plotted derived traces stay selected by default in
  **Export Changes…** even when manual flags or pose edits are present. Use **Pick Prop Tracking
  Features…** inside the dialog (or **Edit → Pick Prop Tracking Features…**, also shown on the
  **Props** tab) to choose landmarks, 3D/kinematics and 2D output targets, and derived channels
  (saved in `.avv` sessions), or click **Plot Derived Channels** to add live kinematic traces to the
  plots (hiding a row is undoable with `Ctrl+Z`, and plotted rows and pins restore when the `.avv`
  session reopens).

Nothing is written until you choose it, and your original pose files are never modified.

### Where corrections are kept

Corrections are saved **next to the pose file**, in `pose_csv_avialfix.csv` (for a `pose.csv`), as soon as you make
them — there is no separate save step, and closing without saving the session does not lose them.
The file is an ordinary CSV of `frame,bodypart,x,y,shown_as` with a commented header, so you can read it in
pandas (`pd.read_csv(path, comment="#")`) or a spreadsheet and see exactly what was changed by hand.

Your pose data is never modified. The imported CSV and its cache are not written to, so deleting the
corrections file restores exactly what the model predicted. Because the corrections live with the
recording rather than with the session, opening the same pose file in a different session — or on a
colleague's machine, if they have the data folder — brings them along.

The session file records only how many corrections each source had. If that number and the
corrections file disagree, or the file has gone missing, AvialSync says so instead of quietly
showing fewer points. If the recording sits somewhere that cannot be written — an archived
acquisition on read-only media — the corrections are kept in the session instead and you are told
so; save the session to keep them.

Accepted corrections and identity swaps are built into derived cache channels so consumers of an edited pose source agree about what is shown. Accepted swaps are saved beside the pose file in `pose_csv_avialswap.csv` (for a `pose.csv`); the original CSV and its imported cache are not changed.

## 3D tracking controls

Tracking files use the existing import path. Every complete channel triplet named `point_x`,
`point_y`, and `point_z` becomes one point in the 3D pane; incomplete triplets remain ordinary
time-series plots. A session's declared skeleton takes precedence; detected connections are
drawn dashed so they remain distinguishable.

When importing a tracking file directly, choose **Use as → 3D pose** to load its XYZ points as
pose data, or choose **2D pose on [camera]** to draw XY points over that video. **Data channels**
keeps the file in the plots. Load the camera videos first if you want to choose a 2D overlay
target. A session plugin can make these choices for the recording; AOL supplies its own pose
roles and camera matches. Your choice is saved with the session and used when it reopens.

Routed tracking sources start with their visual overlay enabled, so all tracking data is visible
by default. In the source card, directly under the file header, **Show overlay** draws a 2D
tracker on its assigned camera or shows a 3D tracker in the 3D view; uncheck it to hide that
source. **Show plot** adds that source's coordinate channels to the plots and starts disabled.
Choose the coordinate channels you want in the source tree first: a landmark appears in the visual
overlay only when all of its required coordinates are checked. Checking or unchecking them creates
no plot rows until **Show plot** is enabled. The two presentation controls are undoable and saved
in the session.

- Drag with the left mouse button to orbit.
- Use the mouse wheel to zoom.
- Select the **Fit View** inward-arrow icon, or double-click the view, to frame the current pose together with any visible 3D physical props and wheels (keeping scene bounds steady across `NaN` pose gaps). Hide **Physical props** or **Wheel model** under **View → Overlays** when you want **Fit View** to frame the animal alone, or choose **Top**, **Side**, or **Front** to snap the 3D camera to an orthographic axis view. Extrapolated ladder rungs, support bars, and derived behavioral arena zones draw dashed in 3D just as in 2D. All controls sit below the scene, aligned with the video tools, and use the same icon style. Reprojection uses a cube-to-flat-frame icon.
- Select the **Display** sliders icon to open the display controls. **Skeleton** chooses Auto, Detected, or Off. **Drawing** chooses Lines or Tubes, and tubes use the numeric **Thickness** as their diameter in the calibration's 3D coordinate units (saved in `.avv` sessions). Use the same units as physical props. Detected bones remain dashed so they cannot be mistaken for anatomy declared by the recording, and switching back to Tubes restores the last positive thickness entered.
- Toggle **3D body-part names** in Display or **View → Overlays** to show or hide tracked point
  labels in the 3D view and snapshots. Both **3D body-part names** and 2D **Body-part names** start
  off by default so the skeleton and apparatus remain uncluttered, and each switch is undoable and
  saved independently with the session.

Display opens a small floating panel, so its options do not require enlarging the 3D pane.
On very narrow panes the compact bottom toolbar can still scroll sideways;
clicking elsewhere or pressing Escape closes the display panel.

## Placing a 3D marker

When you need a point the pose model was not trained on — a landmark on the rig, say — choose **Edit → Add 3D Marker** (or the button beside Fix Tracker). Name the marker, then click it in two or more calibrated cameras on the current frame. As soon as at least two calibrated cameras have clicks, the marker triangulates in 3D (refining to an N-view triangulation if you click further cameras) and draws as a **hollow ring** in every camera and in the 3D view, so it is never mistaken for the model's own points. Adding it is one undo step.

- With **Fix Tracker** on, drag a marker to move it; it is re-placed in 3D when you let go.
- With Fix Tracker off, right-click a marker and choose **Delete 3D marker**.
- A marker exists on the frame it was placed on.

Markers are saved beside the pose files they extend — `<Camera>_eks_custom_markers.csv` next to each
camera's 2D pose file (in `pose-3d/` for a camera without one) and `_eks_custom_markers.csv` next to
the 3D pose — and are read back when the session is opened again. The pose files themselves are never
written.

### The cameras' calibration

A 3D marker, a wheel, and reprojection all need the calibration anipose made for your rig. AvialSync
looks for `pose-3d/calibration_ref.txt` (a small file naming the `.toml` and the videos it covers),
then `calibration.toml` in `pose-3d/`, then in the session folder. If none is found when you place a
marker or a wheel, you choose:

- **Import…** — point at an existing `calibration.toml`. A `calibration_ref.txt` naming it is written
  in `pose-3d/`; copy that file to other experiments filmed with the same rig.
- **Compute** — fit one from this session's 3D pose and its 2D tracking. It projects correctly, but
  its lens numbers are not physical, so use it for projecting and placing points, not for camera
  geometry.

Nothing is overwritten: an existing `calibration_ref.txt` is kept under a dated name, and a fitted
calibration never takes the name of a file already there.

### Checking the 3D pose against the video

**View → Overlays → 3D reprojection** (also the button below the 3D scene) projects every 3D
point back into each camera as a **cross**, beside the 2D tracking's dot: the gap between the two is
the reconstruction's error on that body part. **View → Overlays → 3D reprojection skeleton** draws
the active 3D skeleton limbs on the projected points: limb lines appear in crisp white when only one
pose family is shown on a camera, and switch to dashed pastel sky blue beside a solid white 2D
skeleton when both raw 2D and 3D reprojection skeletons are visible at once (while markers keep their
body-part colours). Switching reprojection on without a calibration does not stop you; a message
offers **Choose Calibration…**.

Use **Edit → Pick Reprojection Markers…** to choose, per camera, which 3D markers are projected on
screen and written to `<Stem>_reprojected.csv` in **File → Export Changes…**. Selections are undoable,
saved in the `.avv` session, and shared between the live overlay and the export so unselected 2D
columns keep their original predictions untouched. Exported `*_reprojected.csv` files can also be
opened or dropped directly back into AvialSync as 2D tracking sources.

![Dual-mode solid white 2D skeleton and dashed sky-blue 3D reprojection skeleton with legend, crosses, and 3D pose view](../_static/screenshots/feature_reprojection_skeleton.png)

![Pick Reprojection Markers choosing which 3D landmarks project onto each calibrated camera](../_static/screenshots/feature_reprojection_markers_dialog.png)

## Physical props

The **Props** tab (also **Edit → Add Physical Prop…**) records the apparatus in the recording:
a **Horizontal ladder**, a **Wheel**, a **Belt**, a **Ball**, or an **Arena / Apparatus**. Choose the kind at the top of the tab;
the controls below change with the kind. Ladder, wheel, belt, ball, and arena placement all support camera clicks (belts and balls also accept typed geometry).
Each accepted edit is one undo step, and each prop is saved as
`pose-3d/<name>_prop.toml` in the recording folder and snapshotted inside `.avv` sessions (and listed under **Inspector → Edits** for review, focus, or undoable deletion). For ladder, belt, ball, and arena marks, solid squares
in the camera views are your clicks; dashed marks are 3D projections or derived zones.

Every kind uses the same **Saved** selector, **New**, **Save**, **Rename…**, and **Remove** buttons above its details (**New** starts a fresh record without touching the selected prop, and editing **Name** on a selected prop before **Save**, or choosing **Rename…**, renames its `_prop.toml` sidecar and prop-tracking selections in place as one undoable step). For belts and balls, **Save** accepts the geometry fields. For arenas, **Save** stays disabled on a new record until at least two anchors are clicked (preventing empty 0-anchor records), and saving an existing arena merges the active shape's parameters into its `_prop.toml` keys without dropping custom fields. For ladders and placed wheels, **Save** writes the accepted record again, including retrying a failed write. Finish ladder clicks with **Save step** and wheel placement with **Done Labelling** first. While an active prop or wheel click draft has recorded clicks, pressing `Ctrl+Z` (**Edit → Undo**) pops the most recent draft click before touching committed session edits, and pressing `Escape` while **Pan Videos** is temporarily active turns **Pan Videos** off first without discarding unfinished clicks. Calibrated multi-camera epipolar guide curves appear during placement clicks and during **Verify Here** / **Check ... mark on later frame**. **Remove** deletes the selected apparatus and marks its saved record removed from future discovery, and **Undo** restores it. Clearing a visual track keeps the apparatus itself. Prop records are written beside the recording as `pose-3d/<name>_prop.toml` (preserving an existing per-camera `pose-3d/` directory when cameras span folders) and are also snapshotted with logical-source relinking inside `.avv` sessions so a saved `.avv` carries its prop state across machines. A save is complete when the background task reports that the prop was saved, and a failed write offers **Retry**.

Current prop records include their camera projections and image corrections, geometry and motion
settings. A prop created with calibrated cameras needs no separate calibration file when reopened.
An uncalibrated prop keeps its 2D clicks and declared geometry; it gains no invented projection. Camera and sensor paths are relative
to the prop file when possible: move the whole recording folder together. Videos and dense sensor
samples remain separate files. Only the current prop format is read; unsupported versions or
unreadable prop files are reported in the notification strip at the bottom of the window and are left
unchanged. After repairing a current file, use its **Retry** action to rescan.

The Wheel page names the saved reference camera and any missing encoder. Open that reference
camera to display rotation; camera pane order does not change which frames name its evidence.
With no bound encoder, or with unavailable readings, bars appear only at the known placement
frame. Load the recorded sensor channel for motion on other frames; gaps remain unknown. Also
check **Wheel model** on the Wheel page (the same action as **View → Overlays → Wheel model**)
if the model is hidden.

![The Props tab with (1) the prop-kind chooser, (2) the prop name field, and (3) Add ladder](../_static/screenshots/feature_props_tab.png)

For a **ladder**, each step is clicked on its own: **Click foothold** records one point, **Click rung
ends** records the two ends of a rung, and **Close outline** joins the last point to the first for a
platform edge. Click the point in each camera where it is visible, use **Next point** for the next one,
then **Save step**. A point clicked in two calibrated cameras is placed in 3D and reports its fit
error; a point seen by one camera stays 2D and is still kept. Steps stay in the order you placed them —
**Move step up** / **Move step down** reorder them, and **Rename selected step**, **Re-click selected
step** and **Remove step** edit one; these are in the step panel's **⋯** menu, with the removals
last. **Save and next step** saves the current observation and starts another of the same kind.
AvialSync never forces observed steps onto one level.

For a regular ladder, choose a **Spacing** mode and enter **Steps in total**:

- **First and last steps:** click a foothold at each end, or both ends of the first and last
  rungs. **Fill between first and last** places the remaining guides between them. The total
  includes both anchors: 30 means two clicked endpoints and 28 estimated steps. If the last
  step is still being clicked, **Save step and fill between** explicitly accepts it first.
- **Two neighbouring rungs:** click both ends of two adjacent rungs, then **Extend from two
  neighbours** repeats their spacing to reach the total.

Full rung ends determine perspective in a shared camera. One-point footholds produce evenly
spaced image guides when seen in one camera, or physical spacing when solved in 3D. Estimates
remain dashed and never become observed clicks; image-only guides do not acquire invented 3D
coordinates. Clicked steps replace their estimates. Set the total to **No guide** (`0`) and choose
**Remove spacing guide** to show only observations.

Auto-numbered generic step names (`Rung 1`, `Step 1`, and extrapolated estimates) stay listed in the
**Props** inspector without drawing text pills over every rung in the 2D cameras and 3D view, while
custom landmark names you assign with **Rename selected step** are drawn on screen. Where the ladder
departs from its regular pattern, choose a **Regularity** tag — missing rung, raised, lowered,
shifted sideways, or irregular — before saving, or select a saved step and use **Set selected step's
regularity**. For a missing rung, click where it would be. The irregularity tag appears on the
overlay even on unnamed rungs, and the clicks remain the step's geometry. **Support** draws how the
rungs are held: **Side rails at rung ends** joins the matching ends of consecutive rungs, and
**Centre beam under rungs** joins their middles. The bars are dashed because they are drawn between
your clicks, not clicked themselves, and they never add or move a rung. In the example, three rungs
are clicked on side rails, the third tagged as raised, and the run is extrapolated to six rungs.
Clicked ends are solid in their camera, while estimates and projections into an unclicked camera are
dashed.

![The ladder controls for (1) clicking a foothold, (2) clicking rung ends, and (3) saving the step](../_static/screenshots/feature_props_ladder_steps.png)

![Clicking a rung end in a calibrated camera](../_static/screenshots/feature_props_ladder_clicks.png)

![The ladder's (1) support bars, (2) total step count, (3) endpoint spacing fill, and (4) step regularity controls](../_static/screenshots/feature_props_ladder_support.png)

![Clicked rungs on side rails with the rest of a regular run extrapolated](../_static/screenshots/feature_props_ladder_viewer.png)

![The Props tab with the measured two-roller belt selected](../_static/screenshots/feature_props_belt.png)

For a **treadmill belt**, measure the apparatus first: the distance between the two roller axles and
the roller radius. Clicks then say where the belt is; your measurements say how big it is.

With two calibrated cameras, choose **Two rollers placed in 3D**, enter **Centre distance** and
**Roller radius**, and choose **Click 4 top corners**. Click the four top-run corners across two or
more calibrated cameras using **Next placement point** (clockwise, counter-clockwise, and paired-end
corner orders are normalized automatically so the roller axles align across the belt width). Re-entering
**Click 4 top corners** or **Click hubs and belt top** on a saved belt pre-fills its existing clicks
so you can step with **Previous placement point** and **Next placement point** to re-click a single
point. Choose **Place
belt from clicks**, then **Save**. The corners give the top plane (facing the
cameras), the direction of travel, the width and the belt's middle; the typed centre distance and
radius give its size. Leave **Centre distance** at **From clicks** to use the clicked span instead.
All four corners stay marked in every camera, and the status reports how flat they are. You can also
type the centres, width and top direction yourself.

With one camera, for example a side view, choose **Two rollers in one camera view**, enter **Centre
distance**, **Roller radius** and **Surface width**, choose **Click hubs and belt top**, and click
in that camera: the first roller's hub, the second roller's hub, the belt's top above the first hub
and the top above the second hub. These four points fix the view's perspective of the belt's side,
so no calibration is needed. The belt is drawn only in that camera and not placed in 3D; a belt mark
can still be tracked there with one click per frame, and travel direction X runs from hub 1 to hub 2.

In either mode the top run is flat. AvialSync draws the top and return surfaces around both
rollers. Its exact loop length is twice the centre separation plus the circumference of one roller;
the curved wraps are used for motion even though the viewer draws them as a surface mesh. Set the
travel direction along the top run. To locate a painted mark from a displacement channel, enter
its reference distance along the loop, select the channel, set **Distance per reading unit** in the
geometry's units, and choose **Bind displacement at current frame**. The top can move while the
roller centres remain fixed. The **Legacy point path** choice opens belts saved with individual
path vertices; use it only when the apparatus cannot be described by two equal rollers.

![The belt's (1) measured centre distance, (2) roller radius, and (3) four-corner placement control](../_static/screenshots/feature_props_belt_geometry.png)

![The belt's (1) measured surface width and (2) top-surface normal components](../_static/screenshots/feature_props_belt_surface_fields.png)

![Four clicked top corners placing the belt in every camera](../_static/screenshots/feature_props_belt_corners.png)

![A one-camera belt placed from its hubs and top in a side view](../_static/screenshots/feature_props_belt_side_view.png)

![The belt's (1) displacement channel, (2) camera-click tracking, and (3) displacement-binding controls](../_static/screenshots/feature_props_belt_evidence.png)

![A stereo-clicked belt mark over the recreated top, return and roller-wrap surface in camera and 3D viewers](../_static/screenshots/feature_props_belt_viewer.png)

For a **ball**, place the sphere directly from camera clicks—either **Calibrated 3D** (`2` centre-plus-surface points or `4+` surface points across two or more calibrated cameras) or **Single-camera 2D rim circle** (`3+` clicks on the ball's visible rim)—or type its centre, radius, and units in the calibration's 3D frame and save its
geometry. Back-hemisphere marks hidden behind the opaque sphere are culled automatically in 2D camera overlays. To use sensor motion, identify the surface mark's world direction on the reference frame,
select four quaternion channels (`w`, `x`, `y`, `z`) from one source, and choose **Bind orientation at
current frame**. The support path or sphere stays fixed while the identified mark follows the
measured channel values. Missing readings leave that mark hidden.

![The ball's (1) centre coordinates, (2) radius, and (3) calibration units](../_static/screenshots/feature_props_ball_geometry.png)

![The recreated ball surface and short labels in camera and 3D viewers](../_static/screenshots/feature_props_ball_viewer.png)

Use **Check ... mark on later frame**, then click the visible mark in a calibrated camera to save
the observed pixel and its difference from the predicted mark. Checks do not change the binding
automatically. The camera overlay and 3D view use the frame actually displayed.

For a channel-bound moving prop, those saved checks also let you align its motion to the video.
Collect at least three checks that span the movement, then choose **Fit belt motion to video** or
**Fit ball motion to video**. AvialSync shows a proposal with its RMS pixel residual and changes
nothing until you choose **Apply proposed ... fit**. A belt proposal adjusts the mark's reference
distance and distance per channel reading in the belt's declared physical units; a ball proposal
calibrates the sensor axes while keeping its reference-frame pose fixed. The raw checks remain in
the sidecar, the accepted fit is undoable, and neither action moves the declared belt/sphere
geometry or changes recording time alignment. If the evidence does not independently constrain a
fit, AvialSync explains what more movement or camera evidence is needed.

For **visual-only belt tracking**, choose **Track belt mark from camera clicks** and click the same
painted mark in two calibrated cameras at the reference frame and each later frame you want to
measure (or, for a one-camera side-view belt, click the mark once in that camera on each observed
frame). When two or more visual keyframes exist on a closed two-roller or side-view belt with no
explicit lap number set, derived kinematics and CSV exports unwrap signed shortest-path modular
travel along the loop automatically, and interpolate intermediate 3D and 2D `surface_mark` positions
between keyframes. Set an explicit integer lap count with **Set belt lap** whenever the belt turned
more than half a loop between two observed keyframes. For **visual-only ball tracking**, choose mark
A, B, or C and click each distinct surface mark in two calibrated cameras on the reference frame.
Repeat the same identities on later frames. Three valid marks give a 3D orientation, and intermediate
frames between visual ball keyframes interpolate orientation by quaternion SLERP and rotate
`landmark_0..2` across 3D and 2D exports. Missing or
ambiguous observations leave orientation unknown. If two camera clicks disagree, check their locations and
the calibration. If a stereo-located belt mark is off the declared path, correct the path or its
units; if ball marks are off the declared sphere, correct its centre, radius or units. AvialSync
keeps the original camera clicks when you edit belt or ball geometry and checks them against the
new declaration. A belt path crossing, ball marks too close together, or marks that do not move
as one rigid sphere also leave motion unknown, with the reason shown in Props. The declared shape
does not automatically shift to fit a mark. These visual tracks use the same Props record and can
be cleared or undone. Clicking a visual mark replaces the prop's channel motion binding.

![The ball's (1) named surface-mark selector and (2) camera-click tracking control](../_static/screenshots/feature_props_ball_evidence.png)

The wheel has its own workflow, described in [Placing a running wheel](#placing-a-running-wheel).

Any accepted wheel, ladder, belt, ball, or arena can also export frame-matched 3D (`<Prop>_prop_3d.csv`) and
per-camera 2D (`<Camera>_<Prop>_prop_2d.csv`) tracking CSVs from **File → Export Changes…** or the
**Exports** tab (one-camera side-view belts, one-camera circle-placed balls, one-camera arenas, and one-camera uncalibrated ladders offer their 2D camera
CSV targets, and one-camera dynamic props such as belts, balls, rotarods, and pendulums also offer a kinematics CSV target for their motion traces). Use **Edit → Pick Prop Tracking Features…** (also on the
**Props** tab and in **Export Changes**) to choose which landmarks (including **Clicked Reference
Only** for clicked wheel bars or ladder steps), output targets (3D / kinematics, per-camera 2D), and optional
derived kinematic channels (`turn_deg`, `angular_velocity_deg_s`, `rim_speed`, `travel`, `speed`,
`quat_w`, `quat_qx`, `quat_qy`, `quat_qz`, `angular_speed_deg_s`, `rpm`, `surface_speed`,
`angle_deg`, `bob_speed`) are written, or select **Plot Derived Channels**
to plot the prop's kinematic traces directly on the timeline (plotted derived channels and pinned rows persist automatically across `.avv` session saves). Exported 3D and 2D prop CSVs re-open
1-to-1 in AvialSync through `3D Tracking (EKS)` and `Tracking Data (2D/3D)`.

### Arenas, optical prop kinematics, operant TTLs, and classical video tracking

- **Arena / Apparatus (`Props` → `Kind: Arena / Apparatus`):** place 14 standardized behavioral arenas,
  mazes, well plates, and operant fixtures (`open_field_box`, `circular_arena`, `y_maze`, `t_maze`, `plus_maze`, `radial_arm`, `barnes`,
  `water_maze`, `beam`, `rotarod`, `zone_object`, `pendulum`, `multi_well`, `operant_lever`) from calibrated multi-camera 3D clicks
  or single-camera metric `PlaneView` clicks and configurable physical dimensions. `y_maze` (`[central hub, arm 1..3 tips]`) and `t_maze` (`[junction hub, stem tip, right tip, left tip]`) use hub-first physical clicks. `plus_maze` takes four arm-tip clicks and emits `center`, `open_arm_1..2`, and `closed_arm_1..2` zones with optional 3D `wall_height` walls on the closed arms. `radial_arm` exposes unit-scaled `arm_count`, `arm_length`, `arm_width`, and `hub_radius`. `open_field_box` and `circular_arena` model annular `border` and `rim` zones with keyhole-free inner holes (`ArenaZone.holes`) for exact wall distances and centroids, and `barnes` prioritizes `target_hole` in `active_zone_id` with configurable `hole_count`, `target_hole`, `hole_radius`, and `hole_ring_radius`. `multi_well` places a `rows × cols` well grid (`well_radius`, `pitch`) from four plate corners, and `operant_lever` places a door or lever from two retracted/extended clicks (`width`). `rotarod` and `pendulum` anchor elapsed motion to `start_time_s` (or the recording's first timestamp, avoiding UTC epoch overflow), and `pendulum` scales gravity by `units` (`mm`, `cm`, `m`), orients the top pivot above the rest bob, and supports **Plot Derived Channels** (`angle_deg`, `angular_velocity_deg_s`, `bob_speed`). Re-entering **Click arena anchors** on a saved arena seeds its existing clicks so **Previous point** and **Next point** can re-click a single anchor in place. Clicked anchors draw solid while derived zones draw dashed across 2D cameras and the 3D view (`View → Overlays → Physical props`).

  ![Placing an Open Field Arena / Apparatus in Props with solid anchors and dashed behavioral zones across 2D cameras and the 3D view](../_static/screenshots/feature_props_arena.png)

- **Optical & Interaction Tools (`Props`):** extract encoder-free wheel spoke rotation, rectified belt travel and speed, or FicTrac-style speckled-ball 3-DOF rotation (calibrated 3D or single-camera orthographic, writing `time, quat_w, quat_qx, quat_qy, quat_qz, omega_deg_s, quality` so `CSVLoader` imports all four quaternion channels without 3D `_x/_y/_z` pose splitting) directly from video on a background task. Use configurable detector thresholds and **Preview (5 s)** to check a `frame_index_at`-mapped VFR window around the playhead before running across the full recording. Candidate CSVs are staged in a disposable temporary folder outside both the cache and recording folders until you accept the proposal in the review dialog. Accepting publishes the CSV beside the recording and replaces any previous wheel encoder binding, binds continuous belt `travel`, or binds the four ball quaternion channels automatically, whereas dismissing cleans up staged files and writes nothing. Choose any camera Operant/Zone ROI from the ROI selector and a detector mode (bright LED luminance, **Dark beam break (occlusion)**, colour cue, **Articulated lever / door**, or lickspout rhythm) to extract `.avv`-persisted synthetic TTL CSVs. Choose any 2D or 3D pose source from the pose selector (incorporating active **Fix Tracker** and **Fix Identities** edits, scaling wheel coordinates by `world_per_unit`, evaluating moving props at each sample's timestamp, and excluding `missing`/`raised`/`lowered` ladder steps from the slip reference plane) to compute animal-to-prop distance, egocentric bearing, head-gaze, zone-occupancy, and ladder/beam foot-slip traces.
- **Arena ROIs & Masks (`Edit → Arena ROIs & Masks…`):** click 2D rectangles, circles, polygons, `rows × cols` multi-well plates (such as 24- or 96-well plates), operant regions, and cross-hatched exclusion masks on any camera view (`View → Overlays → Arena ROIs and masks`). Selecting a saved multi-well ROI populates its `Rows`, `Cols`, and `Well r` fields directly. Refine existing shapes with **Update Selected ROI**, zoom-independent screen-pixel drag **Adjust Handles**, and undoable **Insert Vertex** / **Delete Vertex** on polygons, and save undoably in `<video>_avialroi.toml` beside the video and in `.avv` sessions (all reviewable in **Inspector → Edits**).

  ![Arena ROIs & Masks configuring an arena boundary, an operant region, and an exclusion mask](../_static/screenshots/feature_roi_dialog.png)

- **Calibrate Physical Space from ROI (`Edit → Calibrate Physical Space from ROI…`, also in `Arena ROIs & Masks` and `Props`):** turn known arena or ROI dimensions (`mm`, `cm`, or `m`) into a metric physical coordinate frame without a checkerboard calibration video. Choose **2-Point Scale / Ruler** (2 clicks + measured distance), **4+ Point Planar Floor / ROI Homography** (click 4 or more floor corners, or choose **Seed from Selected ROI / Arena** to pre-fill corners scaled to the camera's frame dimensions from a saved rectangle, well plate, polygon, or Arena prop, with optional per-bodypart height offsets `part=z` for oblique parallax compensation), **6+ Point 3D Box / Arena Camera Fit** (click 6+ non-coplanar floor and wall-top corners with editable **Src Z** heights to fit a camera model, and choose **Apply as Multi-Camera 3D Calibration** to write `calibration.toml` undoably through queued background artifact writes when two or more cameras share those physical box axes), or **Align Existing 3D Pose to Arena** (align 3D landmarks with **Src Z** coordinates onto physical arena `(Origin, +X, +Y)` axes). Fitting previews the projected `+X`/`+Y` axes and floor grid on the video together with per-anchor **Residual** pixel errors and overall RMS residuals in pixels and physical units, and changes nothing until you choose **Apply Physical Calibration** (undoable, saved in `<video>_avialroi.toml` and `.avv` sessions).

  ![Calibrate Physical Space from ROI showing planar floor correspondences and RMS fit residuals](../_static/screenshots/feature_roi_calibration_dialog.png)

- **Map Tracking to Physical Space & Animal Body Form (`Edit → Map Tracking to Physical Space…`, also in `Props` and `Export Changes`):** map any 2D camera tracking or 3D pose recording, incorporating all **Fix Tracker** point corrections and **Fix Identities** swaps, into physical `(X, Y, Z)` coordinates, perspective-corrected speeds, articulated **Physical Body Form** morphometry (`body_length`, `nose_to_tail_distance`, `elongation_ratio`, `spine_bend_deg`, `body_width`, `body_form_area`, and bilateral `stance_width_*`, auto-inferred for rodent, zebrafish, or fly landmarks), and arena zone occupancy, wall distance, and prop distances (2D ROI calibrations are offered only to 2D tracking sources on that same camera, and 3D prop positions are transformed into the active `ArenaProp` or `ROICalibration` rigid frame with `mm`/`cm`/`m` unit conversion before computing `dist_to_<prop>`). Mapping configurations, plotted `physical_pose:*` traces, and live **Show Physical Animal Form in 3D & Video** state are undoable, persist in `.avv` sessions, and auto-refresh when pose edits change. Export `<pose>_physical_3d.csv` from **File → Export Changes…**. Re-importing `<pose>_physical_3d.csv` in `3D Tracking (EKS)` preserves exact VFR/synced `time_s` timestamps and morphometry/zone units with or without its `_avialsync.json` companion.

  ![Map Tracking to Physical Space configuring body-form morphometry, live pyramid plots, and 3D/2D form overlays](../_static/screenshots/feature_physical_pose_dialog.png)

- **Classical Video Tracker & Analyzers (`Edit → Run Video Tracker / Analyzer…`):** run enabled
  `VideoAnalyzerPlugin` analyzers across the full recording or active A–B loop. AvialSync includes the
  zero-AI **Classical Particle & Arena Tracker** in `pip install avialsync` and standalone `.exe`,
  `.dmg`, and `.AppImage` installers (no separate plugin download required), alongside custom lab
  analyzer packages or `~/.avialsync/plugins/` drop-ins enabled in **File → Plugins**. Built-in
  presets cover walking/tethered-WBA flies, multi-well larval zebrafish, wireless rodents with
  noise-calibrated freezing, and wired electrophysiology/miniscope rodents with 4-stage cable erasure
  and dual-LED headstage tracking. Generated 2D/3D pose and kinematic CSVs import automatically so you
  can inspect overlays (`View → Overlays`) and refine any frame with **Fix Tracker**, **Fix
  Identities…**, and **Previous / Next Suspect Frame**.

  ![Run Video Tracker / Analyzer showing the built-in Classical Particle & Arena Tracker and presets](../_static/screenshots/feature_video_analyzer_dialog.png)

![Pick Prop Tracking Features selecting wheel landmarks, 3D/2D CSV targets, and derived kinematic channels](../_static/screenshots/feature_prop_tracking_dialog.png)

## Placing a running wheel

When the animal runs on a wheel, open **Edit → Add Physical Prop…**, select **Wheel** in **Props**,
and choose **Add wheel** there. This uses the same calibrated camera-click workflow. It draws bars
over every camera and in the 3D view, turned from frame to frame by the wheel's encoder. It needs at
least two cameras and their calibration (the same one Add 3D Marker uses).

1. Give the wheel a filename-safe name (spaces, letters, digits, underscores, and hyphens are
   allowed), the **number of bars on the whole wheel**, and the encoder channel that
   turns it. An AOL session fills in the channel for you. The bar count is required: two or three
   neighbouring bars show the spacing between bars, and only the count turns that spacing into the
   wheel's size.
2. Optionally set the **3D units** (the units your calibration was made in, usually mm) and the
   **radius to the bar centres**, measured on the rig. AvialSync reports both your radius and the
   radius the clicks imply. Check the units and bar count when they disagree.
   If they differ by more than 2×, AvialSync tries the radius implied by the clicks instead.

   ![The Add Wheel setup dialog with the name, bar count, 3D units, radius and encoder fields highlighted](../_static/screenshots/feature_props_wheel_setup.png)
3. The Wheel page in the **Props** tab opens when you start placing a wheel. It shows **1A, 1B, 2A, 2B** and optional **3A, 3B**, with a real-click count for
   each. A and B are the two ends of one bar; keep A on the same side for every bar. Click the
   selected point in a camera to place a labelled ring there. **Next Point** or any point button
   changes which end the next click places, so you can work point by point across cameras or mark
   all the points in one camera before moving to another. A camera cue names the selected point and
   whether that camera has a click.
   Click labels remain visible in every camera where you placed them, including cameras
   whose exposures fall slightly apart. They appear on the labeling frame; use
   **Go to Frame** to return after seeking elsewhere.
4. Each end needs real clicks in **at least two calibrated cameras** to locate it in 3D. In an
   unclicked view, AvialSync draws a **dashed diamond labelled “projected”** at the position
   predicted by those clicks and the calibration. Click the diamond to replace the estimate with
   a real observation. The projected point is never saved as a click or used as evidence for the
   fit. If you have only one view of an end, select another point and return when a second view is
   available; that end cannot be located in 3D yet.
5. From the second bar on, the whole wheel is generated after each click and drawn **dashed** as
   a preview. There is no separate Generate step. While it is generating, the Wheel page says
   **Generating wheel…**, and the status bar and **Tasks** panel show the job. A notification
   says when the wheel is first generated, and the Wheel page shows how far the clicks sit from it. Use **Flip Side** (in the step panel's
   **⋯** menu) if the wheel is drawn on the wrong side of the bars, **Undo Click** to take a click back, and **Done Labelling** to save
   the wheel. **Done Labelling** becomes available when **2B** has its second camera click, that is,
   once both ends of bars 1 and 2 have two camera clicks each. It stays available while you label
   bar 3, which is optional and can improve the fit. You can finish with bar 3 only partly clicked:
   those clicks are saved, and the fit uses the two complete bars. If a complete bar 3 does not
   agree with bars 1 and 2, for example because its ends were clicked the other way round, the
   Wheel page says it was left out of the fit. Its clicks are still saved.
   **Done Labelling** exits click mode and is one undo step; **Discard Clicks**, last in the **⋯** menu, exits
   without saving. **More…** shows the legend for clicks and projected estimates.

   ![Wheel bars reconstructed as a dashed preview from stereo-clicked ends](../_static/screenshots/feature_props_wheel_preview.png)

   ![Reviewing the fitted wheel and its measured bar ends in Props](../_static/screenshots/feature_props_wheel_review.png)

   ![Accepted wheel bars shown across calibrated cameras and in the 3D viewer](../_static/screenshots/feature_props_wheel_viewer.png)

The wheel uses the accepted bars as neighbours in click order and remains visible even when it fits
poorly. All real clicks remain saved, including a third bar left out of the fit. A poor fit is
labelled **Poor fit** on the Wheel page, with how far your clicks sit from it; check the clicked bar
ends, the 3D units and the calibration. **Done Labelling** still saves it, and a notification offers
**Re-place**. If you entered a radius more than 2× from what the clicks imply, AvialSync tries a
click-derived radius; the tab says when it uses it. If no other fit exists, the contradicted fit
remains visible for review. The tab also notes when the two radii are about 10× or 100× apart, which
usually means the **3D units**
are wrong, for example cm entered for a calibration in mm. To fix a placed wheel, change its
**3D units** or **Radius** on the Wheel page: it is re-fitted from your original clicks.

Until you check it, the direction the encoder turns the wheel is **assumed**. Go to a frame a few
turns away, select **Verify Here** on the Wheel page, and click any bar end in any camera. Two
such checks measure the direction; the Wheel page says which it is and how far off the checks
were.

To correct repeatable encoder rotation error, select **Adjust Rotation**. On a frame where the
drawn bars are off, drag **Visual rotation** until they sit on the video, then select **Save
Frame**. Repeat on several well-separated frames; saving a frame again replaces its alignment, and
returning to a saved frame shows it. The alignments are saved with the wheel. Then select **Fit
Rotation**: AvialSync calculates a proposed cyclic transfer in the background and shows its RMS
error. Nothing changes until you select **Apply Proposed Fit**; that action is one undo step. The
fit corrects the declared **Ratio** by up to 15%: identical bars cannot tell which extra full bar
gaps passed between frames, so set a substantially different coarse ratio yourself first. Three
well-spaced frames can fit that correction, seven can also fit a first periodic correction, and
eleven can fit two correction terms. If a plugin supplies a calibrated rotation model, it appears
through the same review-and-apply controls rather than changing the wheel automatically. The one
exception is a rig's own default model: an AOL session applies the AOL wheel model to a wheel
placed on its encoder, as a separate undo step, and the wheel's row names that model. It is valid
only while the cameras, wheel and encoder mounting are unchanged; set **Wheel calibration model**
in the AOL settings to use a refitted model file instead. A wheel saved before the default existed keeps its
own model; the session offers the AOL model for it, and **Apply Proposed Fit** takes it.

An AOL encoder is timed by its microsecond counter, which the acquisition resets on the cameras'
first frame, rather than by the logger's wall clock, which runs about 120 ms late. If you
nudged the encoder's offset by hand to make up for that, set it back to zero.

The AOL rig also has its own calibrated wheel, fitted together with that model and a SideCam
camera correction. When a session offers it, select **Use Rig Wheel** (in the notification, or
in the wheel's row) to replace a clicked wheel with it: no clicks are needed, Undo brings the
clicked wheel back, and SideCam's overlays then use the rig's correction. The wheel reads the
encoder between its samples at each camera's own frame time, as the rig's calibration does.

The wheel's bars are thin lines, never points, so they are not mistaken for tracking. Bars behind
the side plate are hidden unless you turn on **View → Overlays → Wheel bars out of sight**. The
**Wheel model** and **Wheel bars out of sight** check boxes at the top of the Wheel page are the
same switches as those View → Overlays entries. Bar count,
units, radius, direction and ratio can be changed on the Wheel page at any time; each change
re-fits the wheel from your original clicks and is one undo step.

**Bar diameter** sets how thick the bars are. In the 3D view the bars become solid cylinders of
that diameter; the camera views keep their plain bar lines. If you entered the wheel's radius as
measured on the rig, type the diameter in the same real units, e.g. 0.3 for a 3 mm bar with the
radius in cm. AvialSync converts it with the ratio between the radius you measured and the one your
clicks imply, and the Wheel page shows that ratio. Without a measured radius, the diameter is in the
calibration's own units. Dragging only previews; releasing the slider or
typing a value keeps it, as one undo step, and it is saved with the wheel. 0 means not set.

A constant delay between the encoder and the cameras goes in the wheel's **Encoder offset**, in
seconds. It is the encoder's own offset, the same number as its row in the **Sources** tab. It
therefore moves the encoder's plots with the wheel, and is one undo step. Adjust it while
watching the bars on a frame where the wheel is turning. Each wheel is saved as
`pose-3d/<name>_prop.toml` in the recording folder, beside a 3D pose when there is one. It is
read back when the recording's videos open, even if no tracking file is loaded. For cameras in
separate subfolders, an existing per-camera `pose-3d/` folder containing `calibration.toml` or
`*_prop.toml` is preserved before falling back to `pose-3d/` under their shared parent folder.

The Add Wheel dialog can remember the last **bar count, 3D units and radius** in AvialSync's
preferences for future wheels. On the first use, leave **Remember this setup** checked if you want
that convenience. On later uses, **Update saved setup** is an optional choice when these values
change. A recording's wheel hint takes precedence, and encoder selection is checked against the
channels loaded in that recording. Choose **Forget saved setup** in the dialog, or reset the wheel
settings in **Preferences → Wheel Setup**, to clear those defaults. This does not remove any wheel
already saved with a recording.

## Getting help

**Help → First Session Tutorial** opens the step-by-step tutorial for a first session, and
**Help → Documentation** opens this guide. Guided panels carry a **Learn more** link to the section
that explains them.

## Screen readers and the keyboard

The plots, the Data Streams lanes, each camera and the 3D view describe themselves to screen
readers when asked: the plots read each shown channel's value at the playhead with its unit, the
lanes read the playhead and each source's span, a camera reads its time and frame, and the 3D view
reads how many points it shows and its viewing angles. Nothing is announced while playback runs.
Every bold (primary) button is reachable with Tab, and Up and Down move between inspector pages.

## Appearance and font size

Choose **View → Theme** (System, Dark, or Light) and **View → Font Size** (System, Small, Medium,
Large, or Extra large) to change colours and text scaling without disturbing your shared time, plot
navigation, playback, or layout; see [Appearance](sessions-and-media.md#appearance) for details.
