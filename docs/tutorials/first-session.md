# Tutorial: inspect a first session

This example uses one camera and one sensor file. The same steps work with several cameras and many
recordings.

The camera and signal data shown in the screenshots are generated examples, not recordings from an
experiment.

For an in-app checklist while reviewing, open **Help → Review Workflow…**.

## 1. Load the camera

![Load the camera](../_static/screenshots/demo_step2_video_loaded.png)

Drag the video into the window (or open a whole recording directory via **File → Open Folder…**, `Ctrl+Shift+O`). Its name appears in the left panel and its image appears in the video area. The readout over the video shows its time, frame number, resolution, and bit depth (and, at **Full** detail under **Preferences → Overlays → Video timecode detail**, its timestamp-derived CFR/VFR rate, nominal rate, codec, pixel format, and file size). Open **Properties…** on the camera for the complete metadata and timing evidence.

## 2. Load the recording

![Load the recording](../_static/screenshots/demo_step3_csv_loaded.png)

Drag the sensor or tracking file into the same window. The import wizard opens for delimited text,
showing the first rows as it will read them. Getting the time column, its format, and its unit right
here is what keeps everything after this honest — [Import sensor and recording
data](importing-data.md) walks every field.

The traces appear below the video.

Use the inspector's **Filter sources and channels** field to find a source or channel across the
loaded recordings. Filtering only narrows the inspector list; it does not unload data or change
visibility.

To spread views across multiple displays, use **View → Detach Plots**, **View → Detach 3D View**,
**View → Detach Imaging**, **View → Inspector → Pop Out Current Inspector Page**, or right-click a
camera and choose **Detach this camera**. Close any detached window or choose **View → Bring Panels
Back** to restore it; named workspaces remember detached positions alongside camera and 3D viewpoints.

## 3. Find an event

Drag the shared time bar, shuttle across `0.25×`–`8×` with `J` / `K` / `L`, or type a timestamp into the time readout until you see a meaningful event. Watch the video, traces, and values in the left panel together — they all show the same instant.

For a copyable text view of the current channel values, sample indices, and camera frames, open the
**Values** inspector page and choose **Text view**.

For a closer look, hold `Ctrl` (`Cmd` on macOS) and roll the mouse wheel over the plots to zoom the
shared time span around the pointer, `Shift`+left-drag (or middle-drag) to pan horizontally, or set
**Time span** and drag the slider below the traces. Switch the plot display mode between
**Stacked**, **Grouped**, **Overlaid**, and **Heatmap** when inspecting dense multi-channel
recordings, or right-click a reference channel and choose **Pin \<channel\> to top**. Every trace keeps the same window:
they sweep left to right together and restart together, because comparing them is the point.

## 4. Mark it

Select **Flag Frame**, or press `M`, to create an annotation at the current time. It records more
than the time: for every camera loaded, it stores that camera's exact frame index. That is what
makes the exported list usable as a corrections file for retraining a pose model — see [Flag frames
and export](annotating-and-exporting.md).

## 5. Save an observation

Use **Snapshot** (`Ctrl+E`) to save the visible video and plots, or mark a range with `[` and `]`
and export a trimmed clip or a slice of the data.

Your source files are never modified. Offsets, mappings, and annotations live in the session file
beside them.

## Next

If your recordings do not line up, [align recordings](synchronization.md) covers offsets, drift, and
fitting an alignment from TTL or frame-trigger evidence.
