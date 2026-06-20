# Project Brief: GNOME Video Capture/Trim/Review Launcher

## Goal
A lightweight GTK4 launcher app on Fedora 43/GNOME that orchestrates three
already-installed GNOME Flatpak apps (Camera, Video Trimmer, Identity) around
one working directory of video files, minimizing manual file-browsing to a
single unavoidable step.

## Architecture decision: plain launcher + file watcher (no bundling, no patching)
Earlier planning explored bundling all three apps' source into one Flatpak to
get around sandbox file-passing limits. That's unnecessary. Launching an
already-installed Flatpak app with `flatpak run <app-id> /path/to/file` already
hands that file to the app via Flatpak's document portal automatically — the
same mechanism a file manager's "Open With" uses. No shared sandbox required.

This means the launcher can be a simple, standalone Python + PyGObject (GTK4)
script run directly on the host — no flatpak-builder, no Rust/Cargo vendoring,
no source patching. Much smaller build than the original plan.

## The three apps (confirmed facts, unchanged from earlier research)

| App | Flatpak ID | Role | Notes |
|---|---|---|---|
| Camera | `org.gnome.Snapshot` | Webcam capture (photo + video) | GTK4+Rust. No CLI args — pure capture, no file-save-path control. Crash bug reported on Fedora 43 (Vulkan/LLVMpipe related, Nov–Dec 2025 Fedora Discussion threads) — test before relying on it. |
| Video Trimmer | `org.gnome.gitlab.YaLTeR.VideoTrimmer` | Lossless ffmpeg stream-copy trim | GTK4+Rust, GPL-3.0-or-later. Opens pre-loaded fine via CLI file arg. Clicking "Trim" always shows its own native save dialog — no flag to skip it. This is the one accepted manual step. |
| Identity | `org.gnome.gitlab.YaLTeR.Identity` | Side-by-side image/video comparison viewer (not a metadata tool) | GTK4+Rust. Accepts multiple files as CLI args, opens each as a tab/comparison pane. Read-only — no save-dialog problem. |

## UI design: file gallery

**Layout**
- Grid of file cards in a scrollable view (`Gtk.ScrolledWindow` + grid/flowbox).
- Sort order: **newest top-left, oldest bottom-right** — standard reverse-chronological
  grid order, wrapping left-to-right then down.
- **Vertical separators between date groups** — a thin vertical divider inserted
  inline between the last card of one day and the first card of the next, rather
  than a horizontal section header. Implementation note: `Gtk.FlowBox` flows
  children in insertion order, so a narrow `Gtk.Separator` (vertical orientation)
  can be inserted as its own flow child at each date boundary — no custom layout
  engine needed, just careful child insertion order.
- Scrollbar handles overflow once the grid exceeds the window height.

**Each file card shows**
- Thumbnail (video frame preview)
- Duration, in **larger/prominent text**
- Full filename, in **smaller text below**
- Rationale: thumbnail + duration are the primary way to visually pair a
  trimmed clip with its original (same thumbnail, shorter duration) at a glance;
  filename is secondary, just for confirmation.

**Open question to confirm**: should raw (untrimmed) and trimmed clips both
stay visible in the same gallery permanently (so the visual pairing trick
works), or should raw originals be hidden/archived once trimmed? Current
assumption based on your description: **both stay visible together.**

**Selection & actions**
- Buttons: **Record New** / **Trim** / **Compare**
- Enablement: Record New always available; Trim enabled with exactly 1 file
  selected; Compare enabled with 2–3 files selected.

## Workflow

1. **Record New** → launch `flatpak run org.gnome.Snapshot` as a subprocess.
   A `Gio.FileMonitor` watches Snapshot's save directory the entire time it's running.
2. On Snapshot exit, grab whatever new file(s) the monitor caught → auto-launch
   `flatpak run org.gnome.gitlab.YaLTeR.VideoTrimmer <file>`. Opens pre-loaded, no Open dialog.
3. User sets in/out points, clicks "Trim" → Trimmer's native save dialog appears
   (the one accepted manual step) → user saves.
4. On Trimmer exit, the gallery rescans the working directory and the new file
   appears as a card (thumbnail + duration + filename), positioned by recency
   with date separators recalculated as needed.
5. User selects 2–3 cards, clicks **Compare** → launch
   `flatpak run org.gnome.gitlab.YaLTeR.Identity <file1> <file2> <file3>`.

## Technical components needed

- **Thumbnails**: prefer reusing GNOME's existing freedesktop thumbnail cache
  via `GnomeDesktop.DesktopThumbnailFactory` (same thumbnails Nautilus shows,
  no regeneration). Fall back to generating one directly via GStreamer (seek to
  ~1s in, grab a frame as a pixbuf) for files too new to be cached yet.
- **Duration**: `GstPbutils.Discoverer` — fast async metadata probe per file,
  no full decode needed.
- **Date grouping**: read file mtime per entry, sort descending, insert a
  vertical separator child when the date changes between consecutive entries.
- **Process launching**: `Gio.Subprocess`/`GLib.Subprocess` (or Python
  `subprocess.Popen`) wrapping `flatpak run <id> [file...]`, with async wait so
  the launcher's own window stays responsive while the child app is in use.
- **File monitoring**: `Gio.FileMonitor`, watching for `CHANGES_DONE_HINT`
  rather than raw `CREATED` events, to avoid grabbing a file mid-write.

## Open items to confirm on the actual machine

1. **Snapshot's save directory** — not documented anywhere found during
   research. Do one test recording and check `~/Videos` (likely a `Webcam` or
   similar subfolder) to get the exact path the file monitor needs to watch.
2. **Working directory layout** — one flat folder for everything (raw + trimmed
   together, relying on thumbnail/duration pairing), or separate raw/trimmed
   subfolders the gallery merges. Leaning toward flat, per the gallery design above.
3. **Whether `org.gnome.Snapshot` is stable enough to use at all** on this
   Fedora 43 install, given the reported crash bug — test first; if broken, the
   fallback discussed earlier was a GStreamer `v4l2src`/`pipewiresrc` capture
   pipeline built directly into the launcher instead of shelling out to Snapshot.

## Next steps (once back at the Fedora machine)

1. Test `org.gnome.Snapshot` directly; confirm it records reliably and note its save path.
2. Decide working directory structure (flat vs. subfolders).
3. Scaffold the Python/PyGObject launcher: gallery widget, file monitor, subprocess launching for the three apps.
4. Implement thumbnail/duration extraction and date-separator sorting logic.
5. Wire up the Record → Trim → refresh → Compare flow end to end.
